import ast
import json
import re
import tomllib
import unittest
from pathlib import Path

import factorio_companion
from factorio_companion.contracts import ACTION_CODECS, PROTOCOL_VERSION

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "factorio_companion"
PRODUCTION_MOD = ROOT / "mods" / "factorio-companion_2.0.0"
NEW_LAYERS = (
    PACKAGE / "contracts",
    PACKAGE / "domain",
    PACKAGE / "application",
    PACKAGE / "ports",
    PACKAGE / "adapters",
    PACKAGE / "capabilities",
    PACKAGE / "geometry",
    PACKAGE / "planning",
)


def python_files(directory):
    return tuple(sorted(directory.rglob("*.py")))


class ArchitectureContractTests(unittest.TestCase):
    def test_release_metadata_publishes_only_mod_version_two(self):
        project = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(project["project"]["version"], "2.0.0")
        self.assertEqual(factorio_companion.__version__, "2.0.0")
        expected = {
            "factorio-companion_2.0.0": "2.0.0",
            "factorio-companion-test-helper_2.0.0": "2.0.0",
            "factorio-companion-fresh-test-marker_2.0.0": "2.0.0",
        }
        for directory, version in expected.items():
            root = ROOT / "mods" / directory
            self.assertTrue(root.is_dir())
            info = json.loads((root / "info.json").read_text(encoding="utf-8"))
            self.assertEqual(info["version"], version)
        self.assertFalse((ROOT / "mods" / "factorio-companion_1.0.0").exists())
        package_script = (ROOT / "scripts" / "package_mod.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('factorio-companion_2.0.0"', package_script)

    def test_domain_and_application_dependency_direction(self):
        failures = []
        for path in python_files(PACKAGE / "domain"):
            failures.extend(
                self._forbidden_imports(
                    path,
                    ("factorio_companion.application", "factorio_companion.adapters"),
                )
            )
        for path in python_files(PACKAGE / "application"):
            failures.extend(
                self._forbidden_imports(
                    path,
                    (
                        "factorio_companion.adapters",
                        "factorio_companion.bridge",
                        "factorio_companion.capabilities",
                        "factorio_companion.contracts",
                        "factorio_companion.state_store",
                    ),
                )
            )
        self.assertEqual(failures, [])

    def test_new_layers_do_not_import_private_cross_module_symbols(self):
        failures = []
        for path in python_files(PACKAGE):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                for alias in node.names:
                    if alias.name.startswith("_"):
                        failures.append(
                            f"{path.relative_to(ROOT)}:{node.lineno}:{alias.name}"
                        )
        self.assertEqual(failures, [])

    def test_procedural_planner_is_only_a_compatibility_facade(self):
        facade = PACKAGE / "procedural_planner.py"
        self.assertLessEqual(
            len(facade.read_text(encoding="utf-8").splitlines()),
            150,
        )
        failures = []
        for path in python_files(PACKAGE):
            if path == facade:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module in {
                    "procedural_planner",
                    "factorio_companion.procedural_planner",
                }:
                    failures.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(failures, [])

    def test_domain_models_do_not_use_untyped_wire_dictionaries(self):
        failures = []
        for path in python_files(PACKAGE / "domain"):
            source = path.read_text(encoding="utf-8")
            if "dict[str, Any]" in source or "Dict[str, Any]" in source:
                failures.append(str(path.relative_to(ROOT)))
        self.assertEqual(failures, [])

    def test_gameplay_capabilities_use_composition_not_inheritance(self):
        failures = []
        contracts = PACKAGE / "capabilities" / "contracts.py"
        for path in python_files(PACKAGE / "capabilities"):
            if path == contracts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.bases:
                    failures.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}:{node.name}"
                    )
        self.assertEqual(failures, [])

    def test_gameplay_capabilities_live_in_capability_packages(self):
        self.assertFalse((PACKAGE / "mission_engine.py").exists())
        required = {"supports", "quote", "compile", "verify"}
        incomplete = []
        for path in python_files(PACKAGE / "capabilities"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                if not node.name.endswith("CapabilityPlanner"):
                    continue
                members = {
                    child.name
                    for child in node.body
                    if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                }
                members.update(
                    target.id
                    for child in node.body
                    if isinstance(child, ast.Assign)
                    for target in child.targets
                    if isinstance(target, ast.Name)
                )
                missing = required - members
                if missing:
                    incomplete.append(
                        f"{path.relative_to(ROOT)}:{node.name}:{sorted(missing)}"
                    )
        self.assertEqual(incomplete, [])

    def test_service_composes_event_driven_mission_supervision(self):
        service = (PACKAGE / "service.py").read_text(encoding="utf-8")
        self.assertIn("EventDrivenMissionSupervisor", service)
        self.assertNotIn("mission_engine", service)

    def test_protocol_manifest_matches_action_codecs(self):
        manifest = json.loads(
            (PACKAGE / "data" / "contracts" / "protocol-v2.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(manifest["protocol_version"], PROTOCOL_VERSION)
        expected = {
            kind.value: list(contract.required_payload_fields)
            for kind, contract in ACTION_CODECS.items()
        }
        self.assertEqual(manifest["action_types"], expected)

    def test_sequential_task_and_coordinate_planner_code_is_deleted(self):
        obsolete_files = (
            PACKAGE / "tasks.py",
            PACKAGE / "task_engine.py",
            PACKAGE / "factory_skills.py",
            PACKAGE / "planner.py",
        )
        self.assertEqual(
            [str(path.relative_to(ROOT)) for path in obsolete_files if path.exists()],
            [],
        )
        forbidden_symbols = {
            "CompanionTask",
            "TaskStep",
            "TaskEngine",
            "BuildPlan",
            "BlueSciencePlanner",
            "to_task",
            "worker_step",
            "upsert_task",
        }
        failures = []
        for path in python_files(PACKAGE):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.ClassDef | ast.FunctionDef)
                    and node.name in forbidden_symbols
                ):
                    failures.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}:{node.name}"
                    )
        self.assertEqual(failures, [])

    def test_lua_bridge_registry_matches_protocol_manifest(self):
        manifest = json.loads(
            (PACKAGE / "data" / "contracts" / "protocol-v2.json").read_text(
                encoding="utf-8"
            )
        )
        bridge = (PRODUCTION_MOD / "fc" / "bridge.lua").read_text(encoding="utf-8")
        registered = set(
            re.findall(
                r'register_bridge_operation\(\s*"([^"]+)"',
                bridge,
            )
        )
        removed = set(manifest["removed_operations"])
        self.assertTrue(removed.isdisjoint(registered))
        self.assertEqual(registered, set(manifest["operations"]))

    def test_module_and_function_size_debt_is_explicit(self):
        exemptions = json.loads(
            (PACKAGE / "data" / "contracts" / "architecture-exemptions.json").read_text(
                encoding="utf-8"
            )
        )
        large_modules = exemptions["large_modules"]
        large_functions = exemptions["large_functions"]
        failures = []
        for path in python_files(PACKAGE):
            relative = path.relative_to(ROOT).as_posix()
            source = path.read_text(encoding="utf-8")
            lines = source.splitlines()
            if len(lines) > 2_000 and relative not in large_modules:
                failures.append(f"large module without exemption: {relative}")
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                if node.end_lineno is None:
                    continue
                if node.end_lineno - node.lineno + 1 <= 250:
                    continue
                if relative not in large_functions:
                    failures.append(
                        f"large function without exemption: {relative}:{node.name}"
                    )
        self.assertEqual(failures, [])

    def test_lua_composition_root_and_module_sizes(self):
        exemptions = json.loads(
            (PACKAGE / "data" / "contracts" / "architecture-exemptions.json").read_text(
                encoding="utf-8"
            )
        )
        large_modules = exemptions["large_lua_modules"]
        control = (PRODUCTION_MOD / "control.lua").read_text(encoding="utf-8")
        self.assertLessEqual(len(control.splitlines()), 300)
        top_level_locals = sum(
            1 for line in control.splitlines() if line.startswith("local ")
        )
        self.assertLessEqual(top_level_locals, 50)

        failures = []
        for path in sorted(PRODUCTION_MOD.rglob("*.lua")):
            relative = path.relative_to(ROOT).as_posix()
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            if line_count > 2_000 and relative not in large_modules:
                failures.append(
                    f"large Lua module without exemption: {relative} ({line_count})"
                )
        self.assertEqual(failures, [])

    def test_only_state_repository_touches_factorio_storage(self):
        failures = []
        repository = PRODUCTION_MOD / "fc" / "state_repository.lua"
        for path in sorted(PRODUCTION_MOD.rglob("*.lua")):
            if path == repository:
                continue
            source = path.read_text(encoding="utf-8")
            if "storage." in source or "storage[" in source:
                failures.append(str(path.relative_to(ROOT)))
        self.assertEqual(failures, [])

    def test_fixture_mutation_and_repair_code_is_not_shipped_in_production(self):
        production = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(PRODUCTION_MOD.rglob("*.lua"))
        )
        forbidden = (
            "test_fixture_mutate",
            "test_mutate",
            "test_register_fixture",
            "tick_fixture_intermediate_flow_repairs",
            "tick_fixture_rail_feeder_repairs",
            "instant_complete",
            "instant_verify",
            "repair_stale_worker_path",
        )
        for value in forbidden:
            self.assertNotIn(value, production)

        helper = ROOT / "mods" / "factorio-companion-test-helper_2.0.0"
        mutation_source = (helper / "mutations.lua").read_text(encoding="utf-8")
        self.assertIn("function mutations.dispatch", mutation_source)
        self.assertIn("prepare_campaign_area", mutation_source)
        self.assertIn("create_fluid_input", mutation_source)
        self.assertIn("local function obstruct", mutation_source)
        self.assertIn("local function mutate_worker_inventory", mutation_source)

    def test_synthetic_remote_adapter_is_helper_gated(self):
        lifecycle = (PRODUCTION_MOD / "fc" / "lifecycle.lua").read_text(
            encoding="utf-8"
        )
        interface = lifecycle.index('remote.add_interface("factorio_companion"')
        guard = lifecycle.rfind(
            "if mission_api.test_helper_enabled() then",
            0,
            interface,
        )
        self.assertGreaterEqual(guard, 0)
        self.assertNotIn("test_mutate", lifecycle[guard : interface + 800])
        adapter = lifecycle[interface : interface + 500]
        self.assertIn("test_approve", adapter)
        self.assertIn("test_approve_mission", adapter)
        self.assertIn("test_report", adapter)
        self.assertIn("test_cancel", adapter)
        self.assertNotIn("test_register", adapter)
        self.assertNotIn("test_spectator", adapter)
        test_adapter = (PRODUCTION_MOD / "fc" / "test_adapter.lua").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("test_register_fixture", test_adapter)
        helper_mutations = (
            ROOT
            / "mods"
            / "factorio-companion-test-helper_2.0.0"
            / "mutations.lua"
        ).read_text(encoding="utf-8")
        self.assertNotIn("test_register_fixture", helper_mutations)
        self.assertIn("source_registration", helper_mutations)

    def test_lua_2_0_state_has_no_migration_chain(self):
        repository = (PRODUCTION_MOD / "fc" / "state_repository.lua").read_text(
            encoding="utf-8"
        )
        self.assertIn('repository.MOD_VERSION = "2.0.0"', repository)
        self.assertIn("repository.SCHEMA_VERSION = 1", repository)
        self.assertIn("repository.PLAN_REVISION_SCHEMA = 6", repository)
        self.assertNotIn("schema_version <", repository)
        self.assertNotIn("storage.fc =", repository)

    def test_plan_revision_schema_six_is_the_only_production_schema(self):
        failures = []
        for path in python_files(PACKAGE):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.keyword) or node.arg != "revision_schema":
                    continue
                is_schema_six = (
                    isinstance(node.value, ast.Constant)
                    and node.value.value == 6
                )
                is_validated_decoder_value = (
                    path
                    in {
                        PACKAGE / "copilot_models.py",
                        PACKAGE / "contracts" / "models" / "planning.py",
                        PACKAGE / "domain" / "planning.py",
                    }
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "revision_schema"
                )
                if not (is_schema_six or is_validated_decoder_value):
                    failures.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(failures, [])

        plans = (PRODUCTION_MOD / "fc" / "plans.lua").read_text(encoding="utf-8")
        self.assertIn(
            "tonumber(plan.revision_schema) ~=\n"
            "    state_repository.PLAN_REVISION_SCHEMA",
            plans,
        )
        self.assertNotRegex(plans, r"revision_schema\s+or\s+[1-5]")
        self.assertNotRegex(plans, r"revision_schema[^\n]*(?:>=|<=|>|<)\s*[1-6]")

    def test_worker_tick_uses_only_the_active_mover_index(self):
        movement = (PRODUCTION_MOD / "fc" / "gui.lua").read_text(encoding="utf-8")
        start = movement.index("function tick_worker_movement()")
        end = movement.index("function handle_path_request_finished", start)
        tick = movement[start:end]
        self.assertIn("for worker_id in pairs(state.active_movers)", tick)
        self.assertNotIn("pairs(state.workers)", tick)
        worker_runtime = (PRODUCTION_MOD / "fc" / "worker_supply.lua").read_text(
            encoding="utf-8"
        )
        self.assertIn("function index_worker_movement", worker_runtime)
        self.assertIn("function unindex_worker_movement", worker_runtime)

    def test_work_queue_uses_the_persisted_active_execution_index(self):
        bridge = (PRODUCTION_MOD / "fc" / "bridge.lua").read_text(
            encoding="utf-8"
        )
        start = bridge.index("function bridge_work_queue(payload)")
        end = bridge.index("function bridge_cancel_execution", start)
        work_queue = bridge[start:end]
        self.assertIn("state_repository.active_execution_ids()", work_queue)
        self.assertNotIn("pairs(state.executions)", work_queue)
        self.assertIn("records_examined = examined", work_queue)

        repository = (PRODUCTION_MOD / "fc" / "state_repository.lua").read_text(
            encoding="utf-8"
        )
        self.assertIn("function repository.rebuild_runtime_indexes()", repository)
        self.assertIn("function repository.store_execution(execution)", repository)

    def test_execution_mutation_collections_are_repository_owned(self):
        assignment = re.compile(
            r"(?:state|ensure_storage\(\))\."
            r"(?:executions|workers|reservations|executed_actions|active_movers)"
            r"\[[^\]]+\]\s*=(?!=)"
        )
        failures = []
        repository = PRODUCTION_MOD / "fc" / "state_repository.lua"
        for path in sorted(PRODUCTION_MOD.rglob("*.lua")):
            if path == repository:
                continue
            source = path.read_text(encoding="utf-8")
            for match in assignment.finditer(source):
                line = source.count("\n", 0, match.start()) + 1
                failures.append(f"{path.relative_to(ROOT)}:{line}")
        self.assertEqual(failures, [])

    def test_protocol_v2_execution_adapter_has_no_task_response_fallback(self):
        adapter = (PACKAGE / "adapters" / "rcon.py").read_text(encoding="utf-8")
        self.assertNotIn('_required_mapping(response, "task")', adapter)

    def test_headless_drivers_use_the_execution_state_package_projection(self):
        failures = []
        for path in sorted((ROOT / "scripts").glob("run_headless_*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr == "work_packages"
                    and isinstance(node.value, ast.Name)
                    and node.value.id in {"execution", "task"}
                ):
                    failures.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(failures, [])

    @staticmethod
    def _forbidden_imports(path, prefixes):
        failures = []
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if any(name.startswith(prefix) for prefix in prefixes):
                    failures.append(f"{path.relative_to(ROOT)}:{node.lineno}:{name}")
        return failures
