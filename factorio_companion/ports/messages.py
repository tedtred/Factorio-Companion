from __future__ import annotations

from typing import Protocol


class PlayerMessagePort(Protocol):
    def send(
        self,
        player_index: int,
        message: str,
        *,
        severity: str = "info",
        idempotency_key: str = "",
    ) -> None: ...
