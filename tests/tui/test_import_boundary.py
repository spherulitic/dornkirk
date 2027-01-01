"""Import, dependency, and packaging boundaries for the optional TUI."""

from __future__ import annotations

import ast
import subprocess
import sys
import tomllib
from pathlib import Path

from tests.tui.helpers import create_main_fixture

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "dornkirk"
TUI_PACKAGE = SRC_ROOT / "tui"
CORE_PACKAGES = (
    "domain",
    "application",
    "storage",
    "rules",
    "pairing",
    "tournament_plan",
    "simulation",
    "assistant",
    "cli",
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


def _top_level(module: str) -> str:
    return module.split(".", maxsplit=1)[0]


def test_core_packages_do_not_import_textual_or_tui() -> None:
    violations: list[str] = []
    for package in CORE_PACKAGES:
        directory = SRC_ROOT / package
        for path in sorted(directory.glob("*.py")):
            for module in sorted(_imported_modules(path)):
                if _top_level(module) in {"textual", "rich"}:
                    violations.append(f"{package}/{path.name}: imports {module}")
                if module == "dornkirk.tui" or module.startswith("dornkirk.tui."):
                    violations.append(f"{package}/{path.name}: imports {module}")
    assert violations == []


def test_tui_panes_avoid_sqlite_storage_assistant_and_sdk_imports() -> None:
    app_path = TUI_PACKAGE / "app.py"
    modules = _imported_modules(app_path)
    forbidden_top = {
        "sqlite3",
        "openai",
        "anthropic",
        "requests",
        "httpx",
        "urllib",
        "http",
        "socket",
        "dornkirk.storage",
        "dornkirk.assistant",
    }
    violations = [
        module
        for module in sorted(modules)
        if _top_level(module) in forbidden_top
        or module == "dornkirk.storage"
        or module.startswith("dornkirk.storage.")
        or module == "dornkirk.assistant"
        or module.startswith("dornkirk.assistant.")
    ]
    assert violations == []
    source = app_path.read_text(encoding="utf-8")
    for token in ("sqlite3", "SELECT ", "INSERT ", "UPDATE ", "DELETE ", "execute("):
        assert token not in source


def test_tui_session_never_imports_textual_sqlite_driver_or_assistant() -> None:
    modules = _imported_modules(TUI_PACKAGE / "session.py")
    forbidden_top = {
        "textual",
        "sqlite3",
        "openai",
        "anthropic",
        "requests",
        "httpx",
        "urllib",
        "http",
        "socket",
    }
    for module in sorted(modules):
        assert _top_level(module) not in forbidden_top, module
        assert module != "dornkirk.assistant", module
        assert not module.startswith("dornkirk.assistant."), module
        assert module != "dornkirk.tui.app", module
        if module.startswith("dornkirk."):
            assert module.split(".", maxsplit=1)[0] == "dornkirk"
            assert module.split(".")[1] in {
                "application",
                "domain",
                "storage",
                "tui",
            }, module


def test_tui_package_never_imports_assistant_or_sdk_modules() -> None:
    forbidden_top = {
        "sqlite3",
        "openai",
        "anthropic",
        "requests",
        "httpx",
        "urllib",
        "http",
        "socket",
    }
    violations: list[str] = []
    for path in sorted(TUI_PACKAGE.glob("*.py")):
        for module in sorted(_imported_modules(path)):
            if _top_level(module) in forbidden_top:
                violations.append(f"{path.name}: imports {module}")
            if (
                module == "dornkirk.assistant" or module.startswith("dornkirk.assistant.")
            ) and path.name != "assistant.py":
                # Only the dedicated provider-independent gateway adapter may use
                # the E7 assistant core; panes/controller never import it directly.
                violations.append(f"{path.name}: imports {module}")
            if module.startswith("dornkirk.") and module.split(".", maxsplit=1)[0] == "dornkirk":
                parts = module.split(".")
                if len(parts) > 1 and parts[1] not in {
                    "application",
                    "domain",
                    "storage",
                    "tui",
                    "assistant",
                }:
                    violations.append(f"{path.name}: imports {module}")
    assert violations == []
    gateway_modules = _imported_modules(TUI_PACKAGE / "assistant.py")
    assert "dornkirk.assistant" in gateway_modules
    assert "dornkirk.storage" not in gateway_modules
    assert "dornkirk.tui.app" not in gateway_modules
    for module in gateway_modules:
        assert _top_level(module) not in {"openai", "anthropic", "requests", "httpx", "sqlite3"}


def test_pyproject_declares_textual_only_as_tui_extra_and_dev_dependency() -> None:
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        data = tomllib.load(handle)
    project = data["project"]
    assert project["dependencies"] == []
    optional = project["optional-dependencies"]
    assert "tui" in optional
    assert any(item.startswith("textual") for item in optional["tui"])
    dev = data["dependency-groups"]["dev"]
    assert any(item.startswith("textual") for item in dev)
    assert project["requires-python"] == ">=3.13"


def test_controller_imports_and_runs_with_textual_blocked(tmp_path: Path) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)
    code = """
import sys
sys.modules["textual"] = None
from dornkirk.tui import TournamentSession
session = TournamentSession()
session.open_tournament(sys.argv[1])
assert session.header().tournament_name == "TUI Invitational"
assert not session.header().assistant_available
assert session.pairings_view().round_number == 3
session.close()
print("controller-ok")
"""
    completed = subprocess.run(
        [sys.executable, "-c", code, str(path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "controller-ok"


def test_module_entry_help_works_without_starting_textual() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "dornkirk.tui", "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "python -m dornkirk.tui" in completed.stdout
    assert "--new" in completed.stdout
    assert "--artifacts" in completed.stdout
    assert "--artifact-dir" in completed.stdout


def test_tui_package_has_no_duplicate_global_widget_ids() -> None:
    app_source = (TUI_PACKAGE / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(app_source)
    ids: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if (
                    keyword.arg == "id"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    ids.append(keyword.value.value)
    duplicates = sorted({widget_id for widget_id in ids if ids.count(widget_id) > 1})
    assert duplicates == []
