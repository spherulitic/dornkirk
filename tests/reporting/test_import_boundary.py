import ast
import sys
from pathlib import Path

REPORTING_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "dornkirk" / "reporting"


def _module_allowed(module: str) -> bool:
    top_level = module.split(".", maxsplit=1)[0]
    if top_level == "dornkirk":
        return module == "dornkirk.reporting" or module.startswith("dornkirk.reporting.")
    return top_level in sys.stdlib_module_names


def test_reporting_package_imports_only_stdlib_and_itself() -> None:
    violations: list[str] = []
    for path in sorted(REPORTING_PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if not _module_allowed(alias.name):
                        violations.append(f"{path.name}: import {alias.name}")
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module is not None
                and not _module_allowed(node.module)
            ):
                violations.append(f"{path.name}: from {node.module} import ...")
    assert violations == []
