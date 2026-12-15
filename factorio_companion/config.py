from __future__ import annotations

import os
from dataclasses import dataclass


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
    def from_env(cls) -> Settings:
        return cls(
            rcon_host=os.getenv("FACTORIO_RCON_HOST", cls.rcon_host),
            rcon_port=int(os.getenv("FACTORIO_RCON_PORT", str(cls.rcon_port))),
            rcon_password=os.getenv("FACTORIO_RCON_PASSWORD", cls.rcon_password),
            bridge_secret=os.getenv("FC_BRIDGE_SECRET", cls.bridge_secret),
            reasoner=os.getenv("FC_REASONER", cls.reasoner),
            openai_api_key=os.getenv("OPENAI_API_KEY", cls.openai_api_key),
            openai_model=os.getenv("OPENAI_MODEL", cls.openai_model),
            openai_reasoning_effort=os.getenv("FC_REASONING_EFFORT", cls.openai_reasoning_effort),
            openai_store=_env_bool("FC_OPENAI_STORE", cls.openai_store),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", cls.anthropic_api_key),
            anthropic_model=os.getenv("ANTHROPIC_MODEL", cls.anthropic_model),
            poll_seconds=float(os.getenv("FC_POLL_SECONDS", str(cls.poll_seconds))),
            log_level=os.getenv("FC_LOG_LEVEL", cls.log_level),
            snapshot_radius=int(os.getenv("FC_SNAPSHOT_RADIUS", str(cls.snapshot_radius))),
            state_path=os.getenv("FC_STATE_PATH", cls.state_path),
            observation_seconds=float(os.getenv("FC_OBSERVATION_SECONDS", str(cls.observation_seconds))),
            alert_cooldown_seconds=float(
                os.getenv("FC_ALERT_COOLDOWN_SECONDS", str(cls.alert_cooldown_seconds))
            ),
            max_workers_per_player_surface=int(
                os.getenv(
                    "FC_MAX_WORKERS_PER_PLAYER_SURFACE",
                    str(cls.max_workers_per_player_surface),
                )
            ),
            reconciliation_seconds=float(
                os.getenv(
                    "FC_RECONCILIATION_SECONDS",
                    str(cls.reconciliation_seconds),
                )
            ),
            actions_per_step=int(
                os.getenv("FC_ACTIONS_PER_STEP", str(cls.actions_per_step))
            ),
            auto_discover_sources=_env_bool(
                "FC_AUTO_DISCOVER_SOURCES",
                cls.auto_discover_sources,
            ),
        )


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
