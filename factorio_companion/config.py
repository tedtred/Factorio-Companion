from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    rcon_host: str = "127.0.0.1"
    rcon_port: int = 27015
    rcon_password: str = ""
    bridge_secret: str = ""
    reasoner: str = "rule_based"
    openai_api_key: str = ""
    openai_model: str = "gpt-5.6-terra"
    openai_reasoning_effort: str = "medium"
    openai_store: bool = False
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    poll_seconds: float = 2.0
    log_level: str = "INFO"
    snapshot_radius: int = 128
    state_path: str = "/state/factorio-companion.db"
    observation_seconds: float = 30.0
    alert_cooldown_seconds: float = 300.0
    max_workers_per_player_surface: int = 2
    reconciliation_seconds: float = 30.0
    actions_per_step: int = 8
    auto_discover_sources: bool = True

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        values: Mapping[str, str] = os.environ if environ is None else environ

        def text(name: str, default: str) -> str:
            return values.get(name, default)

        def flag(name: str, default: bool) -> bool:
            value = values.get(name)
            if value is None:
                return default
            return value.strip().lower() in {"1", "true", "yes", "on"}

        return cls(
            rcon_host=text("FACTORIO_RCON_HOST", cls.rcon_host),
            rcon_port=int(text("FACTORIO_RCON_PORT", str(cls.rcon_port))),
            rcon_password=text("FACTORIO_RCON_PASSWORD", cls.rcon_password),
            bridge_secret=text("FC_BRIDGE_SECRET", cls.bridge_secret),
            reasoner=text("FC_REASONER", cls.reasoner),
            openai_api_key=text("OPENAI_API_KEY", cls.openai_api_key),
            openai_model=text("OPENAI_MODEL", cls.openai_model),
            openai_reasoning_effort=text(
                "FC_REASONING_EFFORT", cls.openai_reasoning_effort
            ),
            openai_store=flag("FC_OPENAI_STORE", cls.openai_store),
            anthropic_api_key=text("ANTHROPIC_API_KEY", cls.anthropic_api_key),
            anthropic_model=text("ANTHROPIC_MODEL", cls.anthropic_model),
            poll_seconds=float(text("FC_POLL_SECONDS", str(cls.poll_seconds))),
            log_level=text("FC_LOG_LEVEL", cls.log_level),
            snapshot_radius=int(
                text("FC_SNAPSHOT_RADIUS", str(cls.snapshot_radius))
            ),
            state_path=text("FC_STATE_PATH", cls.state_path),
            observation_seconds=float(
                text("FC_OBSERVATION_SECONDS", str(cls.observation_seconds))
            ),
            alert_cooldown_seconds=float(
                text("FC_ALERT_COOLDOWN_SECONDS", str(cls.alert_cooldown_seconds))
            ),
            max_workers_per_player_surface=int(
                text(
                    "FC_MAX_WORKERS_PER_PLAYER_SURFACE",
                    str(cls.max_workers_per_player_surface),
                )
            ),
            reconciliation_seconds=float(
                text(
                    "FC_RECONCILIATION_SECONDS",
                    str(cls.reconciliation_seconds),
                )
            ),
            actions_per_step=int(
                text("FC_ACTIONS_PER_STEP", str(cls.actions_per_step))
            ),
            auto_discover_sources=flag(
                "FC_AUTO_DISCOVER_SOURCES",
                cls.auto_discover_sources,
            ),
        )

    @classmethod
    def load(cls, config_path: Path | None = None) -> Settings:
        """Settings for the running service: the config file over the environment.

        ``factorio-companion setup`` and the in-game setup window write the
        config file, so what the player chose there wins. Blank values in the
        file leave the environment's value alone. Harnesses and tests keep
        using ``from_env`` and never see a player's file.
        """

        merged = dict(os.environ)
        path = config_path or default_config_path()
        merged.update(
            {key: value for key, value in read_env_file(path).items() if value}
        )
        return cls.from_env(merged)


def default_config_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
        return root / "FactorioCompanion"
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "factorio-companion"


def default_config_path() -> Path:
    """``FC_CONFIG_FILE`` when set, otherwise a per-user file."""

    explicit = os.environ.get("FC_CONFIG_FILE", "").strip()
    if explicit:
        return Path(explicit)
    return default_config_dir() / "companion.env"


def read_env_file(path: Path) -> dict[str, str]:
    """Parse ``NAME=value`` lines. A missing file is an empty mapping."""

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, NotADirectoryError):
        return {}
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        values[name.strip()] = value.strip()
    return values


def write_env_values(path: Path, updates: Mapping[str, str]) -> None:
    """Set values in a config file, keeping every other line as it is.

    The file can hold an API key, so it is made readable by its owner only
    where the platform supports that.
    """

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, NotADirectoryError):
        lines = []
    remaining = dict(updates)
    result: list[str] = []
    for line in lines:
        name = line.partition("=")[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and name in remaining:
            result.append(f"{name}={remaining.pop(name)}")
        else:
            result.append(line)
    result.extend(f"{name}={value}" for name, value in remaining.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("\n".join(result) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        temporary.chmod(0o600)
    temporary.replace(path)
