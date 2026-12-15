"""Model choice and API key handed over from the in-game setup window.

The mod holds what an administrator typed only until the service collects it
with the ``service_setup`` bridge operation. The service checks the key with
the provider, saves it in its own config file on the host, and swaps the
running reasoner without a restart. The key is never logged and never echoed
back to the game.
"""

from __future__ import annotations

import importlib.util
import logging
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from .config import Settings, write_env_values
from .models import BridgeEvent, BuildIntent, WorldSnapshot
from .reasoners import Reasoner, ReasonerDecision

LOGGER = logging.getLogger("factorio_companion")

KEY_ACCEPTED = "accepted"
KEY_REJECTED = "rejected"
KEY_UNVERIFIED = "unverified"

_PROVIDER_NAMES = {"claude": "Claude", "openai": "OpenAI"}
_REASONER_PROVIDERS = {
    "claude": "claude",
    "anthropic": "claude",
    "openai": "openai",
    "responses": "openai",
}


class SetupBridge(Protocol):
    def request(
        self,
        operation: str,
        payload: dict[str, Any] | None = None,
        *,
        idempotency_key: str = "",
    ) -> dict[str, Any]: ...

    def say(
        self,
        message: str,
        player_index: int | None = None,
        idempotency_key: str = "",
        severity: str = "info",
    ) -> dict[str, Any]: ...


class ModelSwitch:
    """A reasoner whose model can be replaced while the service runs."""

    def __init__(self) -> None:
        self._factory: Callable[[Settings], Reasoner] | None = None
        self._inner: Reasoner | None = None

    def bind(
        self,
        factory: Callable[[Settings], Reasoner],
        settings: Settings,
    ) -> ModelSwitch:
        self._factory = factory
        self._inner = factory(settings)
        return self

    def reconfigure(self, settings: Settings) -> None:
        if self._factory is None:
            raise RuntimeError("the model switch has no reasoner factory")
        self._inner = self._factory(settings)

    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list[Any] | None = None,
    ) -> ReasonerDecision:
        return self._bound().decide(event, snapshot, active_executions)

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent:
        return self._bound().interpret_order(event, snapshot)

    def _bound(self) -> Reasoner:
        if self._inner is None:
            raise RuntimeError("the model switch has no reasoner yet")
        return self._inner


def verify_api_key(provider: str, api_key: str, *, timeout: float = 10.0) -> str:
    """Ask the provider whether it accepts the key, without spending tokens."""

    if provider == "claude":
        request = urllib.request.Request(
            "https://api.anthropic.com/v1/models?limit=1",
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
        )
    elif provider == "openai":
        request = urllib.request.Request(
            "https://api.openai.com/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
    else:
        return KEY_UNVERIFIED
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            return KEY_ACCEPTED
    except urllib.error.HTTPError as exc:
        return KEY_REJECTED if exc.code in {401, 403} else KEY_UNVERIFIED
    except (OSError, ValueError):
        return KEY_UNVERIFIED


def _claude_installed() -> bool:
    return importlib.util.find_spec("anthropic") is not None


class ModelSetup:
    """Collects setup submissions from the game and applies them."""

    def __init__(
        self,
        bridge: SetupBridge,
        settings: Settings,
        switch: ModelSwitch,
        config_path: Path,
        *,
        verify: Callable[[str, str], str] = verify_api_key,
        claude_installed: Callable[[], bool] = _claude_installed,
    ) -> None:
        self._bridge = bridge
        self._settings = settings
        self._switch = switch
        self._config_path = config_path
        self._verify = verify
        self._claude_installed = claude_installed
        self._supported = True

    @property
    def settings(self) -> Settings:
        return self._settings

    def status(self) -> dict[str, Any]:
        provider = _REASONER_PROVIDERS.get(self._settings.reasoner.strip().lower())
        if provider == "claude":
            key = self._settings.anthropic_api_key
        elif provider == "openai":
            key = self._settings.openai_api_key
        else:
            key = ""
        return {"reasoner": provider or "none", "key_configured": bool(key)}

    def poll(self) -> bool:
        """One exchange with the mod. True when a submission was applied."""

        if not self._supported:
            return False
        try:
            response = self._bridge.request(
                "service_setup", {"status": self.status()}
            )
        except RuntimeError as exc:
            if "unknown bridge action" in str(exc):
                self._supported = False
                LOGGER.warning(
                    "The installed mod is older than this service and has no "
                    "in-game setup window. Run setup again to update the mod."
                )
                return False
            raise
        pending = response.get("pending")
        if not isinstance(pending, Mapping):
            return False
        return self._apply(pending)

    def _apply(self, pending: Mapping[str, Any]) -> bool:
        provider = str(pending.get("provider") or "").strip().lower()
        api_key = str(pending.get("api_key") or "").strip()
        raw_player = pending.get("player_index")
        player = raw_player if isinstance(raw_player, int) else None
        if provider == "none":
            self._commit({"FC_REASONER": "rule_based"}, replace(
                self._settings, reasoner="rule_based"
            ))
            self._say(player, "Saved. The companion now uses its built-in rules only.")
            return True
        name = _PROVIDER_NAMES.get(provider)
        if name is None or not api_key:
            self._say(player, "That setup request was incomplete. Nothing changed.")
            return False
        if provider == "claude" and not self._claude_installed():
            self._say(
                player,
                "Claude support is not installed on the host. Run the "
                "installer again there, then press Save once more.",
            )
            return False
        verdict = self._verify(provider, api_key)
        if verdict == KEY_REJECTED:
            self._say(player, f"{name} rejected that API key. Nothing changed.")
            return False
        if provider == "claude":
            updates = {"FC_REASONER": "claude", "ANTHROPIC_API_KEY": api_key}
            settings = replace(
                self._settings, reasoner="claude", anthropic_api_key=api_key
            )
        else:
            updates = {"FC_REASONER": "openai", "OPENAI_API_KEY": api_key}
            settings = replace(
                self._settings, reasoner="openai", openai_api_key=api_key
            )
        saved = self._commit(updates, settings)
        message = f"Saved. The companion now uses {name}."
        if verdict == KEY_UNVERIFIED:
            message = (
                f"Saved, and the companion will use {name}, but the key could "
                "not be checked from the host just now."
            )
        if not saved:
            message += (
                " The host could not write its config file, so this lasts "
                "only until the service restarts."
            )
        self._say(player, message)
        return True

    def _commit(self, updates: Mapping[str, str], settings: Settings) -> bool:
        self._settings = settings
        self._switch.reconfigure(settings)
        LOGGER.info("Model setup changed in game: reasoner=%s", settings.reasoner)
        try:
            write_env_values(self._config_path, updates)
        except OSError as exc:
            LOGGER.warning("Could not save %s: %s", self._config_path, exc)
            return False
        return True

    def _say(self, player: int | None, message: str) -> None:
        self._bridge.say(message, player_index=player)
