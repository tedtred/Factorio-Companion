from __future__ import annotations

from dataclasses import dataclass

from .catalog import MachineSpec, RecipeSpec


class MissingInputError(ValueError):
    def __init__(
        self,
        requirements: dict[str, float],
        diagnostics: dict[str, dict[str, float]] | None = None,
    ):
        self.requirements = requirements
        self.diagnostics = diagnostics or {
            name: {
                "required": rate,
                "declared": 0.0,
                "usable": 0.0,
                "missing": rate,
            }
            for name, rate in requirements.items()
        }
        detail = ", ".join(
            (
                f"{name}: required {values['required']:g}, "
                f"declared {values['declared']:g}, usable {values['usable']:g}, "
                f"missing {values['missing']:g}/min"
            )
            for name, values in sorted(self.diagnostics.items())
            if values["missing"] > 0
        )
        super().__init__(f"registered input endpoints are required for {detail}")


class LayoutTopologyError(ValueError):
    """A placement-relative layout error that no anchor or route seed can fix."""


@dataclass(frozen=True)
class ProductionNode:
    recipe: RecipeSpec
    machine: MachineSpec
    crafts_per_minute: float
    machine_count: int
