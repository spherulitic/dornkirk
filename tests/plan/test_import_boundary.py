"""Ensure the tournament-plan package stays pure and self-contained."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

PLAN_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "dornkirk" / "tournament_plan"


def _module_allowed(module: str) -> bool:
    top_level = module.split(".", maxsplit=1)[0]
    if top_level == "dornkirk":
        return module == "dornkirk.tournament_plan" or module.startswith(
            "dornkirk.tournament_plan."
        )
    return top_level in sys.stdlib_module_names


def _resolve_relative_import(path: Path, node: ast.ImportFrom) -> str | None:
    relative = path.relative_to(PLAN_PACKAGE).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        package = ".".join(["dornkirk", "tournament_plan", *parts[:-1]])
    else:
        module_name = ".".join(["dornkirk", "tournament_plan", *parts])
        package = module_name.rsplit(".", maxsplit=1)[0]
    package_parts = package.split(".")
    drop = node.level - 1
    if drop >= len(package_parts):
        return None
    base = package_parts[: len(package_parts) - drop]
    if node.module:
        base.append(node.module)
    return ".".join(base)


def test_tournament_plan_imports_only_stdlib_and_itself() -> None:
    source_files = sorted(PLAN_PACKAGE.rglob("*.py"))
    assert source_files
    violations: list[str] = []
    for path in source_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if not _module_allowed(alias.name):
                        violations.append(f"{path.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    resolved = _resolve_relative_import(path, node)
                    if resolved is None or not _module_allowed(resolved):
                        violations.append(f"{path.name}: relative import resolving to {resolved!r}")
                    continue
                if node.module is None:
                    violations.append(f"{path.name}: malformed import")
                    continue
                if not _module_allowed(node.module):
                    violations.append(f"{path.name}: from {node.module} import ...")
    assert violations == []
