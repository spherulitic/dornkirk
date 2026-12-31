"""Ensure the assistant package stays provider/UI/storage/network independent."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ASSISTANT_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "dornkirk" / "assistant"
PURE_MODULES = frozenset(
    {
        "bounding.py",
        "decoding.py",
        "errors.py",
        "fake.py",
        "protocol.py",
        "serialization.py",
        "tools.py",
    }
)
DISALLOWED_TOP_LEVEL = frozenset(
    {
        "sqlite3",
        "socket",
        "ssl",
        "http",
        "urllib",
        "ftplib",
        "smtplib",
        "asyncio",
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
        "textual",
        "os",
        "pathlib",
        "shutil",
    }
)
HOSTED_ADAPTER = "openai_compatible.py"
ADAPTER_ALLOWED_TOP_LEVEL = frozenset({"http", "urllib", "socket", "ssl", "os"})
DISALLOWED_DORNKIRK = frozenset(
    {
        "dornkirk.storage",
        "dornkirk.cli",
        "dornkirk.tui",
        "dornkirk.simulation",
    }
)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def _module_disallowed(module: str, *, hosted_adapter: bool = False) -> bool:
    top = module.split(".", maxsplit=1)[0]
    if hosted_adapter and top in ADAPTER_ALLOWED_TOP_LEVEL:
        pass
    elif top in DISALLOWED_TOP_LEVEL:
        return True
    if top not in sys.stdlib_module_names and top != "dornkirk":
        return True
    for prefix in DISALLOWED_DORNKIRK:
        if module == prefix or module.startswith(prefix + "."):
            return True
    return False


def test_assistant_imports_avoid_storage_ui_network_shell_and_sdk() -> None:
    violations: list[str] = []
    for path in sorted(ASSISTANT_PACKAGE.glob("*.py")):
        hosted_adapter = path.name == HOSTED_ADAPTER
        for module in sorted(_imported_modules(path)):
            if _module_disallowed(module, hosted_adapter=hosted_adapter):
                violations.append(f"{path.name}: import {module}")
    assert violations == []


def test_pure_generation_decoding_and_bounds_modules_avoid_llm_and_runtime_io() -> None:
    violations: list[str] = []
    for name in sorted(PURE_MODULES):
        path = ASSISTANT_PACKAGE / name
        for module in sorted(_imported_modules(path)):
            top = module.split(".", maxsplit=1)[0]
            if top in DISALLOWED_TOP_LEVEL:
                violations.append(f"{name}: import {module}")
            if name in {"bounding.py", "decoding.py", "tools.py"} and (
                module.startswith("dornkirk.assistant.runtime")
                or module.startswith("dornkirk.assistant.fake")
                or module.startswith("dornkirk.application.proposals")
            ):
                violations.append(f"{name}: runtime/UI dependency {module}")
            # Pure tool generation/decoding only need domain IDs and validation errors.
            if (
                name in {"bounding.py", "decoding.py", "tools.py"}
                and module.startswith("dornkirk.domain")
                and module
                not in {
                    "dornkirk.domain",
                    "dornkirk.domain.ids",
                    "dornkirk.domain.errors",
                }
            ):
                violations.append(f"{name}: heavy domain dependency {module}")
    assert violations == []


def test_runtime_source_never_calls_confirm_execute_run_or_storage() -> None:
    source = (ASSISTANT_PACKAGE / "runtime.py").read_text(encoding="utf-8")
    for forbidden in (
        "self._client.execute",
        "self._client.confirm",
        "self._client.run",
        "self._client.execute_group",
        "self._client.confirm_group",
        "self._client.run_group",
        ".confirm(",
        "sqlite",
    ):
        assert forbidden not in source


def test_session_source_never_calls_confirm_execute_run_or_storage() -> None:
    source = (ASSISTANT_PACKAGE / "session.py").read_text(encoding="utf-8")
    for forbidden in (
        "self._client.execute",
        "self._client.confirm",
        "self._client.run",
        "self._client.execute_group",
        "self._client.confirm_group",
        "self._client.run_group",
        ".confirm(",
        "sqlite",
        "socket",
        "urllib",
    ):
        assert forbidden not in source


def test_hosted_adapter_is_the_only_assistant_module_with_network_or_env_io() -> None:
    network_modules = {"http", "urllib", "socket", "ssl", "os"}
    for path in sorted(ASSISTANT_PACKAGE.glob("*.py")):
        tops = {module.split(".", maxsplit=1)[0] for module in _imported_modules(path)}
        if path.name == HOSTED_ADAPTER:
            assert "os" in tops
            assert "urllib" in tops
            assert not (tops & {"openai", "anthropic", "requests", "httpx", "sqlite3"})
        else:
            assert not (tops & network_modules), path.name
