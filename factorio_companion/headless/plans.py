from __future__ import annotations

from factorio_companion.bridge import FactorioBridge
from factorio_companion.contracts.models.world import (
    GoalSpec,
)
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner


def make_science_plan(
    bridge: FactorioBridge,
    event_id: int = 60001,
    target_item: str = "automation-science-pack",
):
    inputs = [item.to_dict() for item in bridge.inputs("player", "nauvis", 1)]
    site = bridge.site_context("nauvis", "player", {"x": 0, "y": 0}, 96)
    catalog = PrototypeCatalog.from_dict(
        bridge.prototype_catalog(page_size=200)
    )
    label = (
        "logistic science"
        if target_item == "logistic-science-pack"
        else "automation science"
    )
    goal = GoalSpec(
        id=f"headless-60spm-{event_id}",
        text=f"Build a greenfield 60 SPM {label} factory.",
        title=f"60 SPM {label}",
        player_index=1,
        force="player",
        surface="nauvis",
        created_event_id=event_id,
        target_item=target_item,
        target_rate=60,
        constraints={
            "require_input_endpoints": True,
            "site_blockers": list(site.get("blockers", [])),
        },
    )
    snapshot = WorldSnapshot(
        tick=bridge.ping()["tick"],
        players=[
            PlayerSnapshot(
                1,
                "headless-fixture",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        input_endpoints=inputs,
        site_context=site,
    )
    return ProceduralPlanner(catalog).plan(goal, snapshot)
