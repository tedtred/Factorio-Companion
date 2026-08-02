from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.adapters.mission_coordinator import (
    MissionCoordinator,
)
from factorio_companion.adapters.mission_services import PreparePlanningSnapshot
from factorio_companion.bridge import FactorioBridge
from factorio_companion.capabilities.solid_assembly import (
    SolidAssemblyCapabilityPlanner,
)
from factorio_companion.planning import solid_flow_router, solid_planning
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.rcon import RconClient
from factorio_companion.state_store import CompanionStateStore

ARTIFACTS = ROOT / "artifacts" / "headless-legacy-campaign"


def main() -> None:
    bridge = FactorioBridge(
        RconClient(
            "127.0.0.1",
            27040,
            "factorio-companion-test",
            timeout=30,
        )
    )
    store = CompanionStateStore(ARTIFACTS / "legacy-campaign.sqlite3")
    try:
        mission = next(
            value
            for value in bridge.missions()
            if value.spec.id == "fc-mission-1000001"
        )
        stage = next(
            value
            for value in mission.stages
            if value.id == mission.current_stage_id
        )
        engine = MissionCoordinator(bridge=bridge, state_store=store)
        capabilities = bridge.capabilities(mission.spec.force)
        technologies = tuple(bridge.technologies(mission.spec.force))
        sketch = engine.strategist.plan_sketch(
            mission,
            stage,
            capabilities,
            technologies,
        )
        catalog = PrototypeCatalog.from_dict(
            bridge.prototype_catalog(mission.spec.force)
        )
        snapshot = PreparePlanningSnapshot(bridge, engine.planner).execute(
            mission,
            sketch=sketch,
            catalog=catalog,
        )
        planner = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot,
            catalog,
            engine.planner,
        )
        if os.getenv("FC_PROFILE_FAIL_ROUTES"):
            solid_flow_router.bounded_path = lambda *_args, **_kwargs: []
            solid_flow_router.bounded_path_via = lambda *_args, **_kwargs: []
            solid_flow_router.bounded_path_with_underground = (
                lambda *_args, **_kwargs: None
            )
        if os.getenv("FC_PROFILE_FIRST_LAYOUT"):
            candidate_anchors = solid_planning.solid_candidate_anchors

            def first_candidate(*args, **kwargs):
                return candidate_anchors(*args, **kwargs)[:1]

            solid_planning.solid_candidate_anchors = first_candidate
        if os.getenv("FC_PROFILE_ROUTE_TRACE"):
            route_trace: list[dict[str, object]] = []
            bounded_via = solid_flow_router.bounded_path_via
            bounded_underground = solid_flow_router.bounded_path_with_underground

            def traced_via(start, goal, blocked, max_length, variant, **kwargs):
                started_route = time.perf_counter()
                result = bounded_via(
                    start,
                    goal,
                    blocked,
                    max_length,
                    variant,
                    **kwargs,
                )
                route_trace.append(
                    {
                        "kind": "surface",
                        "start": start.to_dict(),
                        "goal": goal.to_dict(),
                        "blocked": len(blocked),
                        "max_length": max_length,
                        "variant": variant,
                        "result_length": len(result),
                        "elapsed": time.perf_counter() - started_route,
                    }
                )
                (ARTIFACTS / "planner-route-trace.json").write_text(
                    json.dumps(route_trace, indent=2),
                    encoding="utf-8",
                )
                return result

            def traced_underground(
                start,
                goal,
                blocked,
                max_length,
                *args,
                **kwargs,
            ):
                started_route = time.perf_counter()
                result = bounded_underground(
                    start,
                    goal,
                    blocked,
                    max_length,
                    *args,
                    **kwargs,
                )
                route_trace.append(
                    {
                        "kind": "underground",
                        "start": start.to_dict(),
                        "goal": goal.to_dict(),
                        "blocked": len(blocked),
                        "max_length": max_length,
                        "result_length": (
                            len(result.steps) if result is not None else 0
                        ),
                        "elapsed": time.perf_counter() - started_route,
                    }
                )
                (ARTIFACTS / "planner-route-trace.json").write_text(
                    json.dumps(route_trace, indent=2),
                    encoding="utf-8",
                )
                return result

            solid_flow_router.bounded_path_via = traced_via
            solid_flow_router.bounded_path_with_underground = traced_underground
        started = time.perf_counter()
        try:
            plan = planner.compile(sketch, capabilities)
        except Exception as exc:
            elapsed = time.perf_counter() - started
            (ARTIFACTS / "planner-profile-result.txt").write_text(
                (
                    f"elapsed={elapsed:.3f}\n"
                    f"error={type(exc).__name__}: {exc}\n"
                ),
                encoding="utf-8",
            )
            raise
        else:
            elapsed = time.perf_counter() - started
            (ARTIFACTS / "planner-profile-result.txt").write_text(
                f"elapsed={elapsed:.3f}\nactions={len(plan.actions)}\n",
                encoding="utf-8",
            )
    finally:
        bridge.close()
        store.close()


if __name__ == "__main__":
    main()
