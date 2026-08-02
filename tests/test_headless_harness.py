from __future__ import annotations

import json
from pathlib import Path

from factorio_companion.headless import HeadlessScenario


def test_capture_failure_writes_resumable_bounded_artifacts(tmp_path: Path) -> None:
    class Bridge:
        def work_queue(self):
            return [{"execution_id": "execution-1", "phase": "blocked"}]

        def plans(self):
            return [{"plan_id": "plan-1", "status": "approved"}]

        def close(self) -> None:
            pass

    class Scenario(HeadlessScenario):
        def save(self, name: str) -> Path:
            assert name == "failure"
            return self.saves / "failure.zip"

        def bridge(self):
            return Bridge()

    scenario = Scenario("factorio:test", 27015, tmp_path / "artifacts", False)
    scenario.saves.mkdir(parents=True)

    failure = scenario.capture_failure(
        RuntimeError("worker blocked"),
        stage="execution",
        command="python scenario.py",
        details={"execution_id": "execution-1"},
    )

    assert failure["failure_save"] == "failure.zip"
    assert failure["capture_errors"] == []
    assert failure["execution_id"] == "execution-1"
    assert json.loads(
        (scenario.artifact_dir / "execution-state.json").read_text(
            encoding="utf-8"
        )
    )[0]["execution_id"] == "execution-1"
    assert json.loads(
        (scenario.artifact_dir / "factorio-plans.json").read_text(
            encoding="utf-8"
        )
    )[0]["plan_id"] == "plan-1"
    assert json.loads(
        (scenario.artifact_dir / "failure.json").read_text(encoding="utf-8")
    )["error"] == "worker blocked"
