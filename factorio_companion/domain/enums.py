"""Canonical gameplay enumerations."""

from __future__ import annotations

from enum import Enum


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class MissionStatus(str, Enum):
    DRAFTED = "drafted"
    AWAITING_APPROVAL = "awaiting_approval"
    ACTIVE = "active"
    PAUSED_STRATEGY = "paused_strategy"
    BLOCKED = "blocked"
    COMPLETE = "complete"
    CANCELLED = "cancelled"


class MissionStageStatus(str, Enum):
    PENDING = "pending"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    RESEARCHING = "researching"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    BLOCKED = "blocked"
    COMPLETE = "complete"
    CANCELLED = "cancelled"


class FactoryArchitecture(str, Enum):
    AUTO = "auto"
    HYBRID_RAIL = "hybrid-rail"
    RAIL_CITY_BLOCK = "rail-city-block"
    MAIN_BUS = "main-bus"
