from __future__ import annotations

from dataclasses import dataclass

from .actions import MaterialAmount


@dataclass(frozen=True, slots=True)
class CapabilityRequest:
    capability: str
    objective: str
    force: str
    surface: str
    capability_fingerprint: str
    target_rate_per_minute: float = 0
    zone_id: str = ""
    seed: int = 0

    def __post_init__(self) -> None:
        if not self.capability or not self.objective:
            raise ValueError("capability and objective are required")
        if not self.force or not self.surface or not self.capability_fingerprint:
            raise ValueError("capability request requires a world identity")
        if self.target_rate_per_minute < 0:
            raise ValueError("target rate cannot be negative")


@dataclass(frozen=True, slots=True)
class CapabilityQuote:
    capability: str
    supported: bool
    materials: tuple[MaterialAmount, ...] = ()
    power_kw: float = 0
    area_tiles: int = 0
    expected_rate_per_minute: float = 0
    blocker: str = ""

    def __post_init__(self) -> None:
        if not self.capability:
            raise ValueError("capability quote identity is required")
        if self.supported and self.blocker:
            raise ValueError("a supported capability quote cannot have a blocker")
        if not self.supported and not self.blocker:
            raise ValueError("an unsupported capability quote requires a blocker")
        if self.power_kw < 0 or self.area_tiles < 0:
            raise ValueError("capability costs cannot be negative")


@dataclass(frozen=True, slots=True)
class VerificationResult:
    complete: bool
    measured_rates: tuple[tuple[str, float], ...] = ()
    blocker: str = ""

    def __post_init__(self) -> None:
        names = tuple(name for name, _ in self.measured_rates)
        if len(names) != len(set(names)):
            raise ValueError("verification rate names must be unique")
        if self.complete and self.blocker:
            raise ValueError("complete verification cannot have a blocker")
