"""Compiled plans, topology sketches, and strategy candidate repository."""

from __future__ import annotations

import json
import time
from collections.abc import Iterable

from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.domain.planning import PlanRevision

from .transactions import SqliteRepository


class PlanningArtifactRepository(SqliteRepository):
    def save_plan(self, plan: PlanRevision) -> None:
        self.connection.execute(
            """
            INSERT INTO planner_artifacts(
                plan_id, revision, revision_hash, payload_json, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(plan_id, revision)
            DO UPDATE SET
                revision_hash = excluded.revision_hash,
                payload_json = excluded.payload_json
            """,
            (
                plan.plan_id,
                plan.revision,
                plan.revision_hash,
                json.dumps(
                    plan.to_dict(),
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.commit()

    def load_plan(
        self,
        plan_id: str,
        revision: int | None = None,
    ) -> PlanRevision | None:
        if revision is None:
            row = self.connection.execute(
                "SELECT payload_json FROM planner_artifacts "
                "WHERE plan_id = ? ORDER BY revision DESC LIMIT 1",
                (plan_id,),
            ).fetchone()
        else:
            row = self.connection.execute(
                "SELECT payload_json FROM planner_artifacts "
                "WHERE plan_id = ? AND revision = ?",
                (plan_id, revision),
            ).fetchone()
        if row is None:
            return None
        return PlanRevision.from_dict(json.loads(str(row["payload_json"])))

    def save_plan_sketch(self, sketch: PlanSketch) -> None:
        self.connection.execute(
            """
            INSERT INTO plan_sketches(
                sketch_id, mission_id, stage_id, capability_fingerprint,
                payload_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(sketch_id)
            DO UPDATE SET
                mission_id = excluded.mission_id,
                stage_id = excluded.stage_id,
                capability_fingerprint = excluded.capability_fingerprint,
                payload_json = excluded.payload_json
            """,
            (
                sketch.id,
                sketch.mission_id,
                sketch.stage_id,
                sketch.capability_fingerprint,
                json.dumps(
                    sketch.to_dict(),
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.commit()

    def load_plan_sketch(self, sketch_id: str) -> PlanSketch | None:
        row = self.connection.execute(
            "SELECT payload_json FROM plan_sketches WHERE sketch_id = ?",
            (sketch_id,),
        ).fetchone()
        if row is None:
            return None
        return PlanSketch.from_dict(json.loads(str(row["payload_json"])))

    def latest_plan_sketch(
        self,
        mission_id: str,
        stage_id: str,
    ) -> PlanSketch | None:
        row = self.connection.execute(
            """
            SELECT payload_json
            FROM plan_sketches
            WHERE mission_id = ? AND stage_id = ?
            ORDER BY created_at DESC, sketch_id DESC
            LIMIT 1
            """,
            (mission_id, stage_id),
        ).fetchone()
        if row is None:
            return None
        return PlanSketch.from_dict(json.loads(str(row["payload_json"])))

    def save_strategy_candidates(
        self,
        sketch_id: str,
        candidates: Iterable[StrategyCandidate],
    ) -> None:
        now = time.time()
        self.connection.executemany(
            """
            INSERT INTO strategy_candidates(
                candidate_id, sketch_id, planner_id, payload_json, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(candidate_id)
            DO UPDATE SET
                sketch_id = excluded.sketch_id,
                planner_id = excluded.planner_id,
                payload_json = excluded.payload_json
            """,
            [
                (
                    candidate.id,
                    sketch_id,
                    candidate.planner_id,
                    json.dumps(
                        candidate.to_dict(),
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    now,
                )
                for candidate in candidates
            ],
        )
        self.commit()

    def strategy_candidates(self, sketch_id: str) -> list[StrategyCandidate]:
        rows = self.connection.execute(
            """
            SELECT payload_json
            FROM strategy_candidates
            WHERE sketch_id = ?
            ORDER BY candidate_id
            """,
            (sketch_id,),
        ).fetchall()
        return [
            StrategyCandidate.from_dict(json.loads(str(row["payload_json"])))
            for row in rows
        ]
