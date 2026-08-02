"""Compatibility import facade for schema-1 local persistence."""

from .persistence.store import (
    CompanionStateStore as CompanionStateStore,
)
from .persistence.store import (
    FreshDatabaseRequired as FreshDatabaseRequired,
)

__all__ = ["CompanionStateStore", "FreshDatabaseRequired"]
