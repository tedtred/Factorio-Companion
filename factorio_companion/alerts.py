from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass

from factorio_companion.contracts.models.runtime import (
    Alert,
)
from factorio_companion.domain.enums import (
    RiskLevel,
)

from .models import PlayerSnapshot, WorldSnapshot
from .persistence.store import CompanionStateStore


@dataclass
class AlertEngine:
    store: CompanionStateStore
    cooldown_seconds: float = 300.0

    def evaluate(self, snapshot: WorldSnapshot) -> list[Alert]:
        emitted: list[Alert] = []
        for player in snapshot.players:
            for alert in self._player_alerts(snapshot, player):
                if self.store.register_alert(alert, self.cooldown_seconds):
                    emitted.append(alert)
        return emitted

    def _player_alerts(self, snapshot: WorldSnapshot, player: PlayerSnapshot) -> Iterable[Alert]:
        power = snapshot.power.get(player.surface, snapshot.power)
        satisfaction = float(power.get("satisfaction", 1.0)) if isinstance(power, dict) else 1.0
        if satisfaction < 0.85:
            yield self._alert(
                "power-deficit",
                RiskLevel.HIGH if satisfaction < 0.6 else RiskLevel.MEDIUM,
                f"Power satisfaction is {satisfaction:.0%} near {player.name}.",
                snapshot,
                player,
                {"satisfaction": satisfaction},
            )

        nearby_enemies = int(player.nearby_enemies.get("enemy_units", 0))
        if nearby_enemies >= 20:
            yield self._alert(
                "enemy-pressure",
                RiskLevel.HIGH,
                f"{nearby_enemies} enemy units or structures are near {player.name}.",
                snapshot,
                player,
                {"enemy_units": nearby_enemies},
            )

        if player.pollution >= 50 and nearby_enemies > 0:
            yield self._alert(
                "pollution-threat",
                RiskLevel.MEDIUM,
                "The local pollution cloud and nearby enemies are creating attack pressure.",
                snapshot,
                player,
                {"pollution": player.pollution, "enemy_units": nearby_enemies},
            )

        force = snapshot.forces.get(player.force, {})
        if not force.get("current_research") and force.get("researched_technologies"):
            yield self._alert(
                "research-idle",
                RiskLevel.LOW,
                "Research is idle.",
                snapshot,
                player,
                {},
            )

        stalled = snapshot.machine_status.get(player.surface, {}).get("no_input", 0)
        if int(stalled or 0) >= 10:
            yield self._alert(
                "machine-starvation",
                RiskLevel.MEDIUM,
                f"{int(stalled)} nearby machines are waiting for ingredients.",
                snapshot,
                player,
                {"no_input": int(stalled)},
            )

    @staticmethod
    def _alert(
        kind: str,
        severity: RiskLevel,
        message: str,
        snapshot: WorldSnapshot,
        player: PlayerSnapshot,
        data: dict,
    ) -> Alert:
        identity = f"{kind}:{player.index}:{player.force}:{player.surface}"
        fingerprint = hashlib.sha1(identity.encode("utf-8")).hexdigest()
        return Alert(
            fingerprint=fingerprint,
            kind=kind,
            severity=severity,
            message=message,
            player_index=player.index,
            force=player.force,
            surface=player.surface,
            tick=snapshot.tick,
            data=data,
        )
