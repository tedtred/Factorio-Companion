from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sqlite3
import subprocess
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from factorio_companion.state_store import CompanionStateStore

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "factorio_companion"
EXEMPTIONS = PACKAGE / "data" / "contracts" / "architecture-exemptions.json"
COMPATIBILITY_MODULES = (
    "factorio_companion.compact_production",
    "factorio_companion.copilot_models",
    "factorio_companion.fresh_bootstrap",
    "factorio_companion.generic_production",
    "factorio_companion.geometry_emitters",
    "factorio_companion.mission_blueprint",
    "factorio_companion.rail_planner",
    "factorio_companion.state_store",
)


def _python_files() -> tuple[Path, ...]:
    roots = (PACKAGE, ROOT / "scripts", ROOT / "tests")
    return tuple(
        path
        for source in roots
        for path in sorted(source.rglob("*.py"))
        if "__pycache__" not in path.parts
    )


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _source_debt() -> dict[str, object]:
    modules: dict[str, int] = {}
    functions: list[dict[str, object]] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) > 2_000:
            modules[relative] = len(lines)
        for node in ast.walk(_tree(path)):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if node.end_lineno is None:
                continue
            size = node.end_lineno - node.lineno + 1
            if size > 250:
                functions.append(
                    {
                        "module": relative,
                        "name": node.name,
                        "line": node.lineno,
                        "lines": size,
                    }
                )
    return {
        "modules_over_2000": modules,
        "functions_over_250": sorted(
            functions,
            key=lambda value: (
                str(value["module"]),
                int(value["line"]),
            ),
        ),
    }


def _compatibility_imports() -> dict[str, object]:
    edges: dict[str, dict[str, set[str]]] = {
        module: defaultdict(set) for module in COMPATIBILITY_MODULES
    }
    for path in _python_files():
        relative = path.relative_to(ROOT).as_posix()
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.ImportFrom) and node.module in edges:
                edges[node.module][relative].update(alias.name for alias in node.names)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in edges:
                        edges[alias.name][relative].add("*module*")
    return {
        module: [
            {"importer": importer, "symbols": sorted(symbols)}
            for importer, symbols in sorted(importers.items())
        ]
        for module, importers in edges.items()
    }


def _public_symbols() -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for module in COMPATIBILITY_MODULES:
        path = ROOT / (module.replace(".", "/") + ".py")
        tree = _tree(path)
        declared_exports: list[str] | None = None
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(
                isinstance(target, ast.Name) and target.id == "__all__"
                for target in node.targets
            ):
                continue
            value = ast.literal_eval(node.value)
            if isinstance(value, list) and all(
                isinstance(name, str) for name in value
            ):
                declared_exports = value
            break
        symbols = [
            node.name
            for node in tree.body
            if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and not node.name.startswith("_")
        ]
        result[module] = sorted(declared_exports or symbols)
    return result


def _sqlite_schema() -> dict[str, object]:
    with TemporaryDirectory() as directory:
        database = Path(directory) / "architecture-report.db"
        store = CompanionStateStore(str(database))
        store.close()
        connection = sqlite3.connect(database)
        try:
            rows = tuple(
                connection.execute(
                    "SELECT type, name, sql FROM sqlite_master "
                    "WHERE sql IS NOT NULL ORDER BY type, name"
                )
            )
        finally:
            connection.close()
    canonical = "\n".join(f"{kind}|{name}|{sql}" for kind, name, sql in rows)
    return {
        "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "objects": [
            {"type": kind, "name": name, "sql": sql}
            for kind, name, sql in rows
        ],
    }


def report() -> dict[str, object]:
    exemptions = (
        json.loads(EXEMPTIONS.read_text(encoding="utf-8"))
        if EXEMPTIONS.exists()
        else {}
    )
    commit = subprocess.run(
        ("git", "rev-parse", "HEAD"),
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return {
        "schema": 1,
        "commit": commit,
        "limits": {"module_lines": 2_000, "function_lines": 250},
        "exemptions": exemptions,
        "source_debt": _source_debt(),
        "compatibility_imports": _compatibility_imports(),
        "public_symbols": _public_symbols(),
        "sqlite_schema": _sqlite_schema(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Report Factorio Companion architecture debt and contracts."
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    encoded = json.dumps(report(), indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(encoded, end="")
    else:
        args.output.write_text(encoded, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
