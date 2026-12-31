"""Ensure the simulation package stays free of LLM/TUI/network dependencies."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

SIMULATION_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "dornkirk" / "simulation"
PURE_GENERATION_MODULES = frozenset({"prng.py", "seeds.py", "dummy.py", "scenario.py"})
_DISALLOWED_TOP_LEVEL = frozenset(
    {
        "socket",
        "ssl",
        "http",
        "urllib",
        "ftplib",
        "smtplib",
        "asyncio",
        "select",
        "selectors",
        "subprocess",
        "multiprocessing",
        "pty",
        "tty",
        "termios",
        "curses",
        "readline",
        "openai",
        "anthropic",
        "requests",
        "httpx",
    }
)
_PURE_DISALLOWED = frozenset({"random", "secrets", "time"})


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def test_simulation_imports_only_stdlib_dornkirk_and_no_network_tui_llm() -> None:
    violations: list[str] = []
    for path in sorted(SIMULATION_PACKAGE.glob("*.py")):
        for module in sorted(_imported_modules(path)):
            top_level = module.split(".", maxsplit=1)[0]
            if top_level == "dornkirk":
                continue
            if top_level in _DISALLOWED_TOP_LEVEL:
                violations.append(f"{path.name}: import {module}")
                continue
            if top_level not in sys.stdlib_module_names:
                violations.append(f"{path.name}: non-stdlib import {module}")
    assert violations == []


def test_pure_generation_modules_avoid_ambient_randomness_clock_and_io() -> None:
    violations: list[str] = []
    for name in sorted(PURE_GENERATION_MODULES):
        path = SIMULATION_PACKAGE / name
        for module in sorted(_imported_modules(path)):
            top_level = module.split(".", maxsplit=1)[0]
            if top_level in _PURE_DISALLOWED:
                violations.append(f"{name}: import {module}")
            if top_level == "dornkirk" and not (
                module == "dornkirk.simulation" or module.startswith("dornkirk.simulation.")
            ):
                violations.append(f"{name}: cross-layer import {module}")
            if top_level == "dornkirk.storage":
                violations.append(f"{name}: storage import {module}")
            if name != "scenario.py" and module in {"pathlib", "os", "io"}:
                violations.append(f"{name}: filesystem import {module}")
    assert violations == []
