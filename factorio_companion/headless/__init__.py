"""Reusable Factorio headless acceptance harness."""

from .acceptance import assert_acceptance, depot_inventory, drive
from .execution import drive_execution, execution_id_from_stage
from .fixtures import FRESH_TEST_MARKER_MOD, INITIAL_DEPOT
from .harness import (
    FIXTURES,
    PRODUCTION_MOD,
    ROOT,
    TEST_HELPER_MOD,
    HeadlessScenario,
)
from .plans import make_science_plan

__all__ = [
    "HeadlessScenario",
    "FRESH_TEST_MARKER_MOD",
    "FIXTURES",
    "INITIAL_DEPOT",
    "PRODUCTION_MOD",
    "ROOT",
    "TEST_HELPER_MOD",
    "assert_acceptance",
    "depot_inventory",
    "drive",
    "drive_execution",
    "execution_id_from_stage",
    "make_science_plan",
]
