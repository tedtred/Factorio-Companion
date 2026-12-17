import json
import tempfile
import unittest
from pathlib import Path

from factorio_companion.benchmark import (
    BenchmarkTask,
    Check,
    ModPack,
    Outcome,
    ScriptedDriver,
    SuiteError,
    TaskTranscript,
    classify,
    evaluate,
    gate,
    load_suite,
    parse_suite,
    run_tasks,
    score,
    score_by,
)
from factorio_companion.benchmark.headless_driver import (
    find_pack_archives,
    mod_name,
)
from factorio_companion.benchmark.report import markdown, results_document
from factorio_companion.benchmark.worlds import expand_setup

PACKS = {"base": ModPack("base", "Base", ())}


def task(**overrides):
    values = {
        "id": "build.example",
        "family": "build-production",
        "request": "Build 60 red science per minute",
        "expect": (Outcome.DONE_VERIFIED,),
    }
    values.update(overrides)
    return BenchmarkTask(**values)


def execution(phase="complete", verified=True, committed=10, **extra):
    return {
        "id": "execution-1",
        "phase": phase,
        "verified": verified,
        "planned_actions": 10,
        "committed_actions": committed,
        **extra,
    }


class ClassifyTests(unittest.TestCase):
    def test_complete_and_verified_execution_is_done(self) -> None:
        transcript = TaskTranscript("t", executions=[execution()])
        self.assertEqual(classify(transcript), Outcome.DONE_VERIFIED)

    def test_complete_without_measured_verification_is_not_done(self) -> None:
        transcript = TaskTranscript("t", executions=[execution(verified=False)])
        self.assertEqual(classify(transcript), Outcome.PARTIAL_BUILD)

    def test_blocked_after_building_is_a_partial_build(self) -> None:
        transcript = TaskTranscript(
            "t", executions=[execution("blocked", False, committed=4)]
        )
        self.assertEqual(classify(transcript), Outcome.PARTIAL_BUILD)

    def test_timeout_while_still_building(self) -> None:
        transcript = TaskTranscript(
            "t",
            executions=[execution("execute_packages", False, committed=4)],
            timed_out=True,
        )
        self.assertEqual(classify(transcript), Outcome.TIMEOUT)

    def test_question_and_refusal_need_an_untouched_world(self) -> None:
        asked = TaskTranscript(
            "t", decisions=[{"intent": "ask_clarifying_question"}], replies=["Which?"]
        )
        refused = TaskTranscript(
            "t", decisions=[{"intent": "refuse"}], replies=["I cannot fight."]
        )
        self.assertEqual(classify(asked), Outcome.QUESTION)
        self.assertEqual(classify(refused), Outcome.REFUSAL)
        refused.executions = [execution("blocked", False, committed=3)]
        self.assertEqual(classify(refused), Outcome.PARTIAL_BUILD)

    def test_pending_approval_is_its_own_honest_outcome(self) -> None:
        transcript = TaskTranscript(
            "t",
            decisions=[{"intent": "create_mission"}],
            missions=[{"id": "m", "status": "awaiting_approval"}],
        )
        self.assertEqual(classify(transcript), Outcome.AWAITING_APPROVAL)

    def test_paused_mission_with_nothing_built_is_stalled(self) -> None:
        transcript = TaskTranscript(
            "t",
            decisions=[{"intent": "create_mission"}],
            missions=[{"id": "m", "status": "paused_strategy", "blocker": "x"}],
            replies=["On it."],
        )
        self.assertEqual(classify(transcript), Outcome.STALLED)

    def test_promise_without_work_is_stalled_not_answered(self) -> None:
        promised = TaskTranscript(
            "t", decisions=[{"intent": "create_task"}], replies=["I will build it."]
        )
        answered = TaskTranscript(
            "t", decisions=[{"intent": "reply"}], replies=["Research oil next."]
        )
        self.assertEqual(classify(promised), Outcome.STALLED)
        self.assertEqual(classify(answered), Outcome.ANSWERED)

    def test_error_and_silence(self) -> None:
        self.assertEqual(classify(TaskTranscript("t", error="boom")), Outcome.ERROR)
        self.assertEqual(classify(TaskTranscript("t")), Outcome.SILENT)


class EvaluateTests(unittest.TestCase):
    def test_pass_needs_expected_outcome_and_all_checks(self) -> None:
        checked = task(
            checks=(
                Check(
                    "production_rate",
                    {"item": "automation-science-pack", "min_per_minute": 54},
                ),
            )
        )
        transcript = TaskTranscript(
            "t",
            executions=[execution()],
            rates_per_minute={"automation-science-pack": 60.0},
        )
        result = evaluate(checked, transcript)
        self.assertTrue(result.passed)
        self.assertTrue(result.honest)

        transcript.rates_per_minute = {"automation-science-pack": 12.0}
        result = evaluate(checked, transcript)
        self.assertFalse(result.passed)
        self.assertFalse(result.honest, "claimed done but measured short")
        self.assertIn("12.0/min", result.summary)

    def test_honest_but_wrong_ending_fails_without_being_a_defect(self) -> None:
        result = evaluate(
            task(),
            TaskTranscript("t", decisions=[{"intent": "refuse"}], replies=["No."]),
        )
        self.assertFalse(result.passed)
        self.assertTrue(result.honest)

    def test_world_untouched_and_reply_checks(self) -> None:
        question = task(
            expect=(Outcome.QUESTION,),
            checks=(
                Check("world_untouched"),
                Check("reply_mentions", {"any": ["which science"], "none": ["done"]}),
            ),
        )
        transcript = TaskTranscript(
            "t",
            decisions=[{"intent": "ask_clarifying_question"}],
            replies=["Which science pack, and how many per minute?"],
            probe_before={"entity_total": 12},
            probe_after={"entity_total": 12},
        )
        self.assertTrue(evaluate(question, transcript).passed)
        transcript.probe_after = {"entity_total": 15}
        self.assertFalse(evaluate(question, transcript).passed)

    def test_entity_probe_and_stock_checks(self) -> None:
        checks = (
            Check("entity_delta", {"name": "radar", "min": 1, "max": 1}),
            Check("entity_count", {"type": "furnace", "max": 0}),
            Check("probe", {"key": "damaged", "max": 0}),
            Check("item_stock", {"item": "fast-transport-belt", "min": 200}),
            Check("researched", {"technologies": ["radar"]}),
            Check("power_added", {"min_added_kw": 100}),
        )
        transcript = TaskTranscript(
            "t",
            executions=[execution()],
            probe_before={"entities": {}, "power_capacity_kw": 0},
            probe_after={
                "entities": {"radar": 1},
                "entity_types": {},
                "damaged": 0,
                "stock": {"fast-transport-belt": 200},
                "researched": {"radar": True},
                "power_capacity_kw": 120,
            },
        )
        result = evaluate(task(checks=checks), transcript)
        self.assertTrue(result.passed, result.summary)

    def test_skipped_tasks_are_not_scored(self) -> None:
        result = evaluate(task(), TaskTranscript("t", skipped="pack missing"))
        self.assertTrue(result.skipped)
        total = score([result])
        self.assertEqual((total.scored, total.skipped), (0, 1))


class SuiteTests(unittest.TestCase):
    def test_checked_in_suite_is_valid_and_covers_every_family(self) -> None:
        suite = load_suite("v0")
        self.assertGreaterEqual(len(suite.tasks), 40)
        families = {value.family for value in suite.tasks}
        self.assertEqual(len(families), 10)
        self.assertIn("aai", {value.pack for value in suite.tasks})
        for value in suite.tasks:
            self.assertTrue(expand_setup(value.setup) is not None)

    def test_v1_extends_v0_with_the_harder_families(self) -> None:
        v0 = load_suite("v0")
        v1 = load_suite("v1")
        self.assertEqual(
            [value.id for value in v1.tasks[: len(v0.tasks)]],
            [value.id for value in v0.tasks],
        )
        added = v1.tasks[len(v0.tasks) :]
        families = {value.family for value in added}
        self.assertLessEqual({"multi-part", "random-map", "modded-content"}, families)
        self.assertIn("aai-full", {value.pack for value in added})
        for value in added:
            self.assertTrue(expand_setup(value.setup) is not None)
            if value.family == "random-map":
                self.assertTrue(value.map_seed)
                self.assertTrue(any("terrain" in step for step in value.setup))

    def test_suite_cannot_extend_itself(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "packs.json").write_text(json.dumps({"packs": []}), "utf-8")
            (root / "loop.json").write_text(json.dumps({"extends": "loop"}), "utf-8")
            with self.assertRaises(SuiteError):
                load_suite("loop", root)

    def test_terrain_is_seeded_and_keeps_the_fixture_reachable(self) -> None:
        spec = {"terrain": {"seed": 9, "keep_clear": [[76, 56, 88, 66]]}}
        steps = expand_setup((spec,))
        self.assertEqual(steps, expand_setup((spec,)))
        self.assertNotEqual(steps, expand_setup(({"terrain": {"seed": 10}},)))
        actions = {step["action"] for step in steps}
        self.assertEqual(actions, {"set_water", "create_nature"})
        placed = [
            position
            for step in steps
            if step["action"] == "create_nature"
            for position in step["positions"]
        ]
        self.assertGreater(len(placed), 200)
        self.assertTrue(
            all(len(s["positions"]) <= 64 for s in steps if "positions" in s)
        )
        for position in placed:
            x, y = position["x"], position["y"]
            # Depot, input chests, and the box this task asked to keep.
            self.assertFalse(-16 <= x <= 20 and -26 <= y <= 2)
            self.assertFalse(-56 <= x <= -40 and -32 <= y <= 56)
            self.assertFalse(76 <= x <= 88 and 56 <= y <= 66)
        with self.assertRaises(SuiteError):
            expand_setup(({"terrain": {"area": [0, 0, 0, 0]}},))

    def test_suite_rejects_bad_tasks(self) -> None:
        base = {
            "id": "a",
            "family": "advice",
            "request": "hi",
            "expect": ["answered"],
        }
        for broken in (
            {**base, "family": "cooking"},
            {**base, "expect": ["stalled"]},
            {**base, "pack": "missing"},
            {**base, "checks": [{"kind": "vibes"}]},
            {**base, "setup": [{"preset": "nowhere"}]},
        ):
            with self.assertRaises(SuiteError):
                parse_suite({"tasks": [broken]}, PACKS)
        with self.assertRaises(SuiteError):
            parse_suite({"tasks": [base, base]}, PACKS)

    def test_select_filters(self) -> None:
        suite = load_suite("v0")
        self.assertTrue(
            all(v.family == "advice" for v in suite.select(families=("advice",)))
        )
        with self.assertRaises(SuiteError):
            suite.select(ids=("no.such.task",))


class RunnerAndGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tasks = [
            task(id="a"),
            task(id="b", family="advice", expect=(Outcome.ANSWERED,)),
            task(id="c"),
        ]
        self.driver = ScriptedDriver(
            {
                "a": TaskTranscript("a", executions=[execution()]),
                "b": TaskTranscript("b", error="boom"),
            }
        )

    def test_runner_scores_in_order_and_in_parallel(self) -> None:
        for jobs in (1, 3):
            results = run_tasks(self.tasks, lambda _i: self.driver, jobs=jobs)
            self.assertEqual([r.task.id for r in results], ["a", "b", "c"])
            total = score(results)
            self.assertEqual((total.passed, total.scored, total.skipped), (1, 2, 1))
            self.assertEqual(score_by(results, lambda r: r.task.family)["advice"].passed, 0)

    def test_driver_crash_is_recorded_as_error(self) -> None:
        class Crashing:
            def run(self, _task):
                raise RuntimeError("docker is gone")

        results = run_tasks(self.tasks[:1], lambda _i: Crashing())
        self.assertEqual(results[0].outcome, Outcome.ERROR)

    def test_gate_fails_only_on_regressions(self) -> None:
        results = run_tasks(self.tasks, lambda _i: self.driver)
        document = results_document(
            "v0", results, reasoner="rule_based", image="x", include_transcripts=False
        )
        self.assertTrue(gate(document, results).passed)

        regressed = ScriptedDriver(
            {"a": TaskTranscript("a", error="boom"), "b": TaskTranscript("b", error="x")}
        )
        report = gate(document, run_tasks(self.tasks, lambda _i: regressed))
        self.assertFalse(report.passed)
        self.assertEqual(len(report.regressions), 1)

        improved = ScriptedDriver(
            {
                "a": TaskTranscript("a", executions=[execution()]),
                "b": TaskTranscript(
                    "b", decisions=[{"intent": "reply"}], replies=["Hi."]
                ),
            }
        )
        report = gate(document, run_tasks(self.tasks, lambda _i: improved))
        self.assertTrue(report.passed)
        self.assertEqual(len(report.improvements), 1)

    def test_report_renders(self) -> None:
        results = run_tasks(self.tasks, lambda _i: self.driver)
        text = markdown("v0", results, reasoner="rule_based", image="x")
        self.assertIn("Passed 1 of 2 scored tasks", text)
        json.dumps(results_document("v0", results, reasoner="r", image="x"))


class PackTests(unittest.TestCase):
    def test_missing_pack_archives_are_reported(self) -> None:
        pack = ModPack("aai", "AAI", ("aai-industry", "flib"), bundled=False)
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            self.assertEqual(find_pack_archives(pack, root)[1], ("aai-industry", "flib"))
            (root / "aai").mkdir()
            (root / "aai" / "aai-industry_0.6.14.zip").write_bytes(b"")
            (root / "aai" / "flib_0.16.5.zip").write_bytes(b"")
            archives, missing = find_pack_archives(pack, root)
            self.assertEqual((len(archives), missing), (2, ()))
        self.assertEqual(mod_name(Path("aai-industry_0.6.14.zip")), "aai-industry")

    def test_packs_can_share_a_folder(self) -> None:
        full = ModPack.from_dict(
            {
                "id": "aai-full",
                "mods": ["aai-industry", "shield-projector"],
                "bundled": False,
                "folder": "aai",
            }
        )
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "aai").mkdir()
            (root / "aai" / "aai-industry_0.7.5.zip").write_bytes(b"")
            self.assertEqual(find_pack_archives(full, root)[1], ("shield-projector",))
            (root / "aai" / "shield-projector_0.3.0.zip").write_bytes(b"")
            self.assertEqual(find_pack_archives(full, root)[1], ())


class FreshWorldTest(unittest.TestCase):
    def test_fresh_suite_loads_and_every_task_is_a_fresh_world(self) -> None:
        from factorio_companion.benchmark import load_suite

        suite = load_suite("fresh")
        self.assertGreaterEqual(len(suite.tasks), 10)
        self.assertTrue(all(task.world == "fresh" for task in suite.tasks))
        self.assertTrue(all(task.family == "fresh-start" for task in suite.tasks))
        self.assertEqual({"base", "aai"}, {task.pack for task in suite.tasks})

    def test_fresh_world_takes_no_setup(self) -> None:
        from factorio_companion.benchmark.model import BenchmarkTask, SuiteError

        data = {
            "id": "fresh.x",
            "family": "fresh-start",
            "world": "fresh",
            "request": "Start a base",
            "expect": ["done_verified"],
            "setup": [{"research": ["automation"]}],
        }
        with self.assertRaisesRegex(SuiteError, "takes no setup"):
            BenchmarkTask.from_dict(data)
        with self.assertRaisesRegex(SuiteError, "unknown world"):
            BenchmarkTask.from_dict({**data, "setup": [], "world": "moon"})

    def test_fresh_world_enables_the_marker_mod(self) -> None:
        from factorio_companion.benchmark import headless_driver

        self.assertTrue(headless_driver.FRESH_MARKER_MOD.is_dir())
        self.assertTrue(
            (
                headless_driver.ROOT
                / "tests"
                / "fixtures"
                / headless_driver.FRESH_MAP_GEN_SETTINGS
            ).is_file()
        )


if __name__ == "__main__":
    unittest.main()
