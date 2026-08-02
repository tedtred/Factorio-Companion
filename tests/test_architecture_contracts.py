import ast
import json
import unittest
from pathlib import Path

from factorio_companion.contracts import ACTION_CODECS, PROTOCOL_VERSION

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "factorio_companion"
NEW_LAYERS = (
    PACKAGE / "contracts",
    PACKAGE / "domain",
    PACKAGE / "application",
    PACKAGE / "ports",
    PACKAGE / "adapters",
    PACKAGE / "capabilities",
    PACKAGE / "geometry",
)


def python_files(directory):
    return tuple(sorted(directory.rglob("*.py")))


class ArchitectureContractTests(unittest.TestCase):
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
                self._forbidden_imports(path, ("factorio_companion.adapters",))
            )
        self.assertEqual(failures, [])

    def test_new_layers_do_not_import_private_cross_module_symbols(self):
        failures = []
        for directory in NEW_LAYERS:
            for path in python_files(directory):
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

    def test_domain_models_do_not_use_untyped_wire_dictionaries(self):
        failures = []
        for path in python_files(PACKAGE / "domain"):
            source = path.read_text(encoding="utf-8")
            if "dict[str, Any]" in source or "Dict[str, Any]" in source:
                failures.append(str(path.relative_to(ROOT)))
        self.assertEqual(failures, [])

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

    def test_module_and_function_size_debt_is_explicit(self):
        exemptions = json.loads(
            (
                PACKAGE
                / "data"
                / "contracts"
                / "architecture-exemptions.json"
            ).read_text(encoding="utf-8")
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
                    failures.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}:{name}"
                    )
        return failures
