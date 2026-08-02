from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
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
COMPATIBILITY_FACADES = {
    "factorio_companion.compact_production": PACKAGE / "compact_production.py",
    "factorio_companion.contracts.models": PACKAGE / "contracts" / "models" / "__init__.py",
    "factorio_companion.contracts.models.enums": PACKAGE / "contracts" / "models" / "enums.py",
    "factorio_companion.contracts.models.factory": PACKAGE / "contracts" / "models" / "factory.py",
    "factorio_companion.contracts.models.mission": PACKAGE / "contracts" / "models" / "mission.py",
    "factorio_companion.contracts.models.planning": PACKAGE / "contracts" / "models" / "planning.py",
    "factorio_companion.contracts.models.technology": PACKAGE / "contracts" / "models" / "technology.py",
    "factorio_companion.contracts.models.world": PACKAGE / "contracts" / "models" / "world.py",
    "factorio_companion.copilot_models": PACKAGE / "copilot_models.py",
    "factorio_companion.procedural_planner": PACKAGE / "procedural_planner.py",
}
BOUNDARY_FACADES = {
    "factorio_companion.state_store": PACKAGE / "state_store.py",
}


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


def _source_metrics() -> dict[str, object]:
    modules: dict[str, int] = {}
    all_modules: list[dict[str, object]] = []
    all_functions: list[dict[str, object]] = []
    total_lines = 0
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        total_lines += len(lines)
        all_modules.append({"module": relative, "lines": len(lines)})
        if len(lines) > 2_000:
            modules[relative] = len(lines)
        for node in ast.walk(_tree(path)):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if node.end_lineno is None:
                continue
            size = node.end_lineno - node.lineno + 1
            if size > 250:
                all_functions.append(
                    {
                        "module": relative,
                        "name": node.name,
                        "line": node.lineno,
                        "lines": size,
                    }
                )
            else:
                all_functions.append(
                    {
                        "module": relative,
                        "name": node.name,
                        "line": node.lineno,
                        "lines": size,
                    }
                )
    sorted_functions = sorted(
        all_functions,
        key=lambda value: (-int(value["lines"]), str(value["module"]), int(value["line"])),
    )
    return {
        "production_modules": len(all_modules),
        "production_lines": total_lines,
        "largest_modules": sorted(
            all_modules,
            key=lambda value: (-int(value["lines"]), str(value["module"])),
        )[:10],
        "largest_functions": sorted_functions[:10],
        "modules_over_2000": modules,
        "functions_over_250": sorted(
            (
                function
                for function in all_functions
                if int(function["lines"]) > 250
            ),
            key=lambda value: (
                str(value["module"]),
                int(value["line"]),
            ),
        ),
    }


def _compatibility_imports() -> dict[str, object]:
    compatibility_modules = tuple(COMPATIBILITY_FACADES) + tuple(BOUNDARY_FACADES)
    edges: dict[str, dict[str, set[str]]] = {
        module: defaultdict(set) for module in compatibility_modules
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
    facade_paths = COMPATIBILITY_FACADES | BOUNDARY_FACADES
    for module, path in facade_paths.items():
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


def _module_name(path: Path) -> str:
    relative = path.relative_to(ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _dependency_graph() -> dict[str, object]:
    modules = {
        _module_name(path): path
        for path in sorted(PACKAGE.rglob("*.py"))
    }
    graph: dict[str, set[str]] = {name: set() for name in modules}
    for name, path in modules.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for node in ast.walk(_tree(path)):
            imported: list[str] = []
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    relative = "." * node.level + (node.module or "")
                    try:
                        imported.append(importlib.util.resolve_name(relative, package))
                    except (ImportError, ValueError):
                        continue
                elif node.module:
                    imported.append(node.module)
            graph[name].update(
                target for target in imported if target in modules and target != name
            )

    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []
    cycles: set[tuple[str, ...]] = set()

    def visit(node: str) -> None:
        if node in visited:
            return
        if node in visiting:
            start = stack.index(node)
            cycle = stack[start:] + [node]
            rotations = (
                tuple(cycle[index:-1] + cycle[:index] + [cycle[index]])
                for index in range(len(cycle) - 1)
            )
            cycles.add(min(rotations))
            return
        visiting.add(node)
        stack.append(node)
        for target in sorted(graph[node]):
            visit(target)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for node in sorted(graph):
        visit(node)
    return {
        "modules": len(graph),
        "edges": sum(len(targets) for targets in graph.values()),
        "cycles": [list(cycle) for cycle in sorted(cycles)],
    }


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
    commit = subprocess.run(
        ("git", "rev-parse", "HEAD"),
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return {
        "schema": 2,
        "commit": commit,
        "limits": {"module_lines": 2_000, "function_lines": 250},
        "architecture_exemptions_present": EXEMPTIONS.exists(),
        "source_metrics": _source_metrics(),
        "dependency_graph": _dependency_graph(),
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
