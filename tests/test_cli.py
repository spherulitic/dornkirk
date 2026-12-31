from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dornkirk import cli
from dornkirk.application import Actor, ChangeSource, ProposalClient, TournamentService
from dornkirk.domain import TournamentStatus
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import load_plan_toml, parse_plan_toml, plan_digest


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "dornkirk.cli", *args],
        cwd=cwd or _repository_root(),
        capture_output=True,
        text=True,
        check=False,
    )


def _example_plan_path() -> str:
    return str(_repository_root() / "examples" / "lab_plan.toml")


def _example_scenario_path() -> str:
    return str(_repository_root() / "examples" / "lab_scenario.toml")


def test_prepare_cli_creates_setup_database_with_human_attribution(tmp_path: Path) -> None:
    target = tmp_path / "prepared.db"
    result = _run_cli(
        "prepare",
        _example_plan_path(),
        "--database",
        str(target),
        "--actor-id",
        "operator-1",
        "--actor-name",
        "Operator One",
    )
    assert result.returncode == 0, result.stderr
    assert "Prepared 'Dornkirk Example Lab' in setup stage at version 1" in result.stdout
    assert "effective_plan_exportable: yes" in result.stdout
    assert "tournament.prepare by operator-1 (human)" in result.stdout
    assert target.exists()
    assert sorted(item.name for item in tmp_path.iterdir()) == ["prepared.db"]

    plan = load_plan_toml(_example_plan_path())
    with SqliteTournamentRepository.open(target) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        history = service.audit_history()
        view = service.get_tournament_plan()
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 1
    assert len(history) == 1
    entry = history[0]
    assert entry.operation == "tournament.prepare"
    assert entry.actor == Actor("operator-1", "Operator One")
    assert entry.source is ChangeSource.HUMAN
    assert "proposal_id" in entry.details_dict()
    assert tournament.prepared_plan is not None
    assert tournament.prepared_plan.digest == plan_digest(plan)
    assert view.effective_plan is not None
    assert view.missing_schedule == ()
    exported = view.export_toml()
    assert parse_plan_toml(exported) == view.effective_plan


def test_prepare_cli_refuses_existing_target_invalid_plan_and_cleans_up_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "real.db"
    result = _run_cli("prepare", _example_plan_path(), "--database", str(target))
    assert result.returncode == 0, result.stderr
    original_bytes = target.read_bytes()

    refused = _run_cli("prepare", _example_plan_path(), "--database", str(target))
    assert refused.returncode == 1
    assert "refusing to overwrite existing target" in refused.stderr
    assert target.read_bytes() == original_bytes
    assert sorted(item.name for item in tmp_path.iterdir()) == ["real.db"]

    invalid_plan = tmp_path / "invalid_plan.toml"
    invalid_plan.write_text(
        'plan_version = 1\n\n[tournament]\nname = "Broken"\nplanned_rounds = 1\n'
        'ruleset = { identifier = "wespa", version = "0.1" }\n',
        encoding="utf-8",
    )
    invalid_target = tmp_path / "invalid.db"
    invalid = _run_cli("prepare", str(invalid_plan), "--database", str(invalid_target))
    assert invalid.returncode == 1
    assert "invalid plan" in invalid.stderr
    assert not invalid_target.exists()

    missing_parent_target = tmp_path / "missing" / "target.db"
    missing_parent = _run_cli(
        "prepare", _example_plan_path(), "--database", str(missing_parent_target)
    )
    assert missing_parent.returncode == 1
    assert "parent directory does not exist" in missing_parent.stderr
    assert not missing_parent_target.exists()

    # Failure after the file was created must remove the new database and sidecars.
    failing_target = tmp_path / "failing.db"

    def failing_execute(self: object, proposal_id: str, *, handler: object = None) -> object:
        del self, proposal_id, handler
        raise RuntimeError("injected prepare failure")

    monkeypatch.setattr(ProposalClient, "execute", failing_execute)
    assert cli.main(["prepare", _example_plan_path(), "--database", str(failing_target)]) == 1
    assert not failing_target.exists()
    assert not Path(f"{failing_target}-journal").exists()


def test_cli_usage_help_errors_do_not_create_files(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()

    help_result = _run_cli("--help", cwd=workdir)
    assert help_result.returncode == 0
    assert "prepare" in help_result.stdout
    assert "run" in help_result.stdout
    assert "batch" in help_result.stdout
    assert sorted(workdir.iterdir()) == []

    usage = _run_cli("run", cwd=workdir)
    assert usage.returncode == 2
    assert "usage:" in usage.stderr.lower()
    assert sorted(workdir.iterdir()) == []

    output = tmp_path / "should-not-exist"
    invalid_plan = tmp_path / "bad_plan.toml"
    invalid_plan.write_text("not = valid", encoding="utf-8")
    bad = _run_cli(
        "run",
        str(invalid_plan),
        _example_scenario_path(),
        "--output",
        str(output),
        cwd=workdir,
    )
    assert bad.returncode == 1
    assert "invalid plan" in bad.stderr
    assert not output.exists()


def test_run_cli_writes_artifacts_and_refuses_existing_output(tmp_path: Path) -> None:
    output = tmp_path / "run"
    result = _run_cli(
        "run",
        _example_plan_path(),
        _example_scenario_path(),
        "--output",
        str(output),
    )
    assert result.returncode == 0, result.stderr
    assert "Simulation completed" in result.stdout
    assert (output / "tournament.db").exists()
    assert (output / "run.json").exists()
    assert (output / "report.html").exists()
    document = json.loads((output / "run.json").read_text(encoding="utf-8"))
    assert document["ok"] is True
    assert document["summary"]["completed_round_count"] == 6

    before = {
        name: (output / name).read_bytes() for name in ("tournament.db", "run.json", "report.html")
    }
    refused = _run_cli(
        "run",
        _example_plan_path(),
        _example_scenario_path(),
        "--output",
        str(output),
    )
    assert refused.returncode == 1
    assert "not empty" in refused.stderr
    assert {
        name: (output / name).read_bytes() for name in ("tournament.db", "run.json", "report.html")
    } == before

    # The simulate alias is supported and JSON scenarios are accepted.
    scenario_json = tmp_path / "scenario.json"
    scenario_json.write_text(
        json.dumps(
            {
                "scenario_version": 1,
                "master_seed": 20260404,
                "dummy_results": {"rating_influence": 0.25},
                "scripted_results": [
                    {
                        "division": "division-1",
                        "round": 1,
                        "board": 1,
                        "score_1": 500,
                        "score_2": 320,
                        "players": ["a1", "a2"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    json_output = tmp_path / "json-run"
    simulated = _run_cli(
        "simulate",
        _example_plan_path(),
        str(scenario_json),
        "--output",
        str(json_output),
    )
    assert simulated.returncode == 0, simulated.stderr
    assert (json_output / "run.json").exists()


def test_run_cli_returns_nonzero_on_failed_simulation_but_writes_artifacts(
    tmp_path: Path,
) -> None:
    plan_path = tmp_path / "failure_plan.toml"
    plan_path.write_text(
        """plan_version = 1

[tournament]
name = "CLI Failure Lab"
planned_rounds = 4
ruleset = { identifier = "wespa", version = "0.1" }

[[players]]
key = "a"
name = "Alice"

[[players]]
key = "b"
name = "Bob"

[[players]]
key = "c"
name = "Cara"

[[players]]
key = "d"
name = "Dan"

[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = ["a", "b", "c", "d"]

[[schedule]]
division = "all"
rounds = "1-4"
strategy = "round_robin"
""",
        encoding="utf-8",
    )
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text("scenario_version = 1\nmaster_seed = 1\n", encoding="utf-8")
    output = tmp_path / "failed-run"
    result = _run_cli("run", str(plan_path), str(scenario_path), "--output", str(output))
    assert result.returncode == 1
    assert "Simulation failed" in result.stdout
    assert "unsupported_round_number" in result.stderr
    assert (output / "tournament.db").exists()
    assert (output / "run.json").exists()
    assert (output / "report.html").exists()


def test_batch_cli_success_failure_and_output_safety(tmp_path: Path) -> None:
    output = tmp_path / "batch"
    success = _run_cli(
        "batch",
        _example_plan_path(),
        _example_scenario_path(),
        "--seeds",
        "1-2",
        "--output",
        str(output),
    )
    assert success.returncode == 0, success.stderr
    assert "Batch completed" in success.stdout
    assert "2 completed, 0 failed" in success.stdout
    assert sorted(item.name for item in output.iterdir()) == [
        "batch.json",
        "batch_report.html",
        "seed-1",
        "seed-2",
    ]
    document = json.loads((output / "batch.json").read_text(encoding="utf-8"))
    assert document["ok"] is True
    assert document["requested_seeds"] == [1, 2]
    assert (output / "seed-1" / "run.json").exists()
    assert (output / "seed-2" / "report.html").exists()

    refused = _run_cli(
        "batch",
        _example_plan_path(),
        _example_scenario_path(),
        "--seeds",
        "1",
        "--output",
        str(output),
    )
    assert refused.returncode == 1
    assert "not empty" in refused.stderr

    invalid_seed_root = tmp_path / "invalid-seeds"
    invalid = _run_cli(
        "batch",
        _example_plan_path(),
        _example_scenario_path(),
        "--seeds",
        "3-1",
        "--output",
        str(invalid_seed_root),
    )
    assert invalid.returncode == 1
    assert "exceeds end" in invalid.stderr
    assert not invalid_seed_root.exists()

    plan_path = tmp_path / "failure_plan.toml"
    plan_path.write_text(
        """plan_version = 1

[tournament]
name = "CLI Batch Failure"
planned_rounds = 4
ruleset = { identifier = "wespa", version = "0.1" }

[[players]]
key = "a"
name = "Alice"

[[players]]
key = "b"
name = "Bob"

[[players]]
key = "c"
name = "Cara"

[[players]]
key = "d"
name = "Dan"

[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = ["a", "b", "c", "d"]

[[schedule]]
division = "all"
rounds = "1-4"
strategy = "round_robin"
""",
        encoding="utf-8",
    )
    scenario_path = tmp_path / "failure_scenario.toml"
    scenario_path.write_text("scenario_version = 1\nmaster_seed = 1\n", encoding="utf-8")
    failed_root = tmp_path / "failed-batch"
    failed = _run_cli(
        "batch",
        str(plan_path),
        str(scenario_path),
        "--seeds",
        "1-2",
        "--output",
        str(failed_root),
    )
    assert failed.returncode == 1
    assert "Batch failed" in failed.stdout
    assert "FAILED" in failed.stderr
    assert "round=4" in failed.stderr
    failed_document = json.loads((failed_root / "batch.json").read_text(encoding="utf-8"))
    assert failed_document["status"] == "failed"
    assert failed_document["counts"] == {"requested": 2, "completed": 0, "failed": 2}
    assert (failed_root / "seed-1" / "report.html").exists()
    assert (failed_root / "seed-2" / "report.html").exists()

    # Existing non-empty batch output is refused without modification.
    before = sorted(item.name for item in failed_root.iterdir())
    refused_failed = _run_cli(
        "batch",
        str(plan_path),
        str(scenario_path),
        "--seeds",
        "1",
        "--output",
        str(failed_root),
    )
    assert refused_failed.returncode == 1
    assert "not empty" in refused_failed.stderr
    assert sorted(item.name for item in failed_root.iterdir()) == before
