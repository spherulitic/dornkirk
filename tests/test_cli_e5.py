"""Headless CLI coverage for E5 plans, options, as-of metadata, and Quartile blocks."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from dornkirk.application import TournamentService
from dornkirk.domain import TournamentStatus
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    KingOfTheHillOptions,
    QuartileOptions,
    parse_plan_toml,
    plan_digest,
)


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "dornkirk.cli", *args],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
        check=False,
    )


def _write_plan(path: Path, *, planned_rounds: int, count: int, schedule: str) -> Path:
    keys = tuple(f"p{index:02d}" for index in range(1, count + 1))
    players = "\n".join(
        f'''[[players]]
key = "{key}"
name = "Player {key}"
rating = {2100 - index * 25}
'''
        for index, key in enumerate(keys)
    )
    text = f"""plan_version = 1

[tournament]
name = "CLI E5 Lab"
planned_rounds = {planned_rounds}
ruleset = {{ identifier = "wespa", version = "0.1" }}

{players}

[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = {json.dumps(list(keys))}

{schedule}
"""
    path.write_text(text, encoding="utf-8")
    return path


def _write_scenario(path: Path, master_seed: int = 7) -> Path:
    path.write_text(
        f"scenario_version = 1\nmaster_seed = {master_seed}\n",
        encoding="utf-8",
    )
    return path


def test_cli_prepare_run_batch_for_e5_plan_fields(tmp_path: Path) -> None:
    plan_path = _write_plan(
        tmp_path / "e5_plan.toml",
        planned_rounds=4,
        count=8,
        schedule="""[[schedule]]
division = "open"
rounds = "1-3"
strategy = "quartile"
strategy_version = "1"
as_of_round = 0
options = { block_start_round = 1, seed = 123 }

[[schedule]]
division = "open"
rounds = "4"
strategy = "swiss"
strategy_version = "1"
as_of_round = 2
options = { allowed_repeats = 2 }
""",
    )
    scenario_path = _write_scenario(tmp_path / "scenario.toml")
    plan = parse_plan_toml(plan_path.read_text(encoding="utf-8"))

    database = tmp_path / "prepared.db"
    prepared = _run_cli("prepare", str(plan_path), "--database", str(database))
    assert prepared.returncode == 0, prepared.stderr
    assert "effective_plan_exportable: yes" in prepared.stdout
    with SqliteTournamentRepository.open(database) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        view = service.get_tournament_plan()
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.prepared_plan is not None
    assert tournament.prepared_plan.digest == plan_digest(plan)
    schedules = {policy.round_number: policy for policy in tournament.pairing_schedule[0].rounds}
    assert [schedules[number].as_of_round for number in (1, 2, 3, 4)] == [0, 0, 0, 2]
    assert schedules[1].options_json == '{"block_start_round":1,"seed":123}'
    assert schedules[4].options_json == '{"allowed_repeats":2}'
    assert view.effective_plan is not None
    assert parse_plan_toml(view.export_toml()) == view.effective_plan
    parsed_export = parse_plan_toml(view.export_toml())
    schedule_entries = parsed_export.schedule.entries
    assert schedule_entries[0].as_of_round == 0
    assert schedule_entries[0].options == QuartileOptions(block_start_round=1, seed=123)
    assert any(
        entry.options == QuartileOptions(block_start_round=1, seed=123)
        for entry in schedule_entries
    )

    run_output = tmp_path / "run"
    run_result = _run_cli(
        "run",
        str(plan_path),
        str(scenario_path),
        "--output",
        str(run_output),
    )
    assert run_result.returncode == 0, run_result.stderr
    assert "Simulation completed" in run_result.stdout
    run_document = json.loads((run_output / "run.json").read_text(encoding="utf-8"))
    assert run_document["ok"] is True
    pairing_seeds = run_document["seeds"]["pairing"]
    assert [item["strategy_identifier"] for item in pairing_seeds] == [
        "quartile",
        "quartile",
        "quartile",
        "swiss",
    ]
    assert [item["seed"] for item in pairing_seeds[:3]] == [123, 123, 123]
    assert all(item["source"] == "plan" for item in pairing_seeds[:3])
    assert pairing_seeds[3]["source"] == "derived"
    open_resolved = run_document["plan"]["resolved"]["schedule"][0]
    assert [round_["as_of_round"] for round_ in open_resolved["rounds"]] == [0, 0, 0, 2]
    assert run_document["effective_plan"]["digest"] is not None

    batch_output = tmp_path / "batch"
    batch_result = _run_cli(
        "batch",
        str(plan_path),
        str(scenario_path),
        "--seeds",
        "1-2",
        "--output",
        str(batch_output),
    )
    assert batch_result.returncode == 0, batch_result.stderr
    assert "2 completed, 0 failed" in batch_result.stdout
    batch_document = json.loads((batch_output / "batch.json").read_text(encoding="utf-8"))
    assert batch_document["ok"] is True
    assert batch_document["counts"] == {"requested": 2, "completed": 2, "failed": 0}
    seed_one = json.loads((batch_output / "seed-1" / "run.json").read_text(encoding="utf-8"))
    seed_two = json.loads((batch_output / "seed-2" / "run.json").read_text(encoding="utf-8"))
    assert seed_one["ok"] is True and seed_two["ok"] is True
    assert seed_one["seeds"]["pairing"] != seed_two["seeds"]["pairing"]
    for seed_document in (seed_one, seed_two):
        assert [
            item["seed"]
            for item in seed_document["seeds"]["pairing"]
            if item["strategy_identifier"] == "quartile"
        ] == [123, 123, 123]


def test_cli_new_strategy_failure_reports_structured_artifact_and_nonzero(
    tmp_path: Path,
) -> None:
    plan_path = _write_plan(
        tmp_path / "bad_quartile.toml",
        planned_rounds=1,
        count=4,
        schedule="""[[schedule]]
division = "open"
rounds = "1"
strategy = "quartile"
""",
    )
    scenario_path = _write_scenario(tmp_path / "scenario.toml", master_seed=4)
    output = tmp_path / "failed-run"
    result = _run_cli("run", str(plan_path), str(scenario_path), "--output", str(output))
    assert result.returncode == 1
    assert "Simulation failed" in result.stdout
    assert "Failure [pairing/pair_round]" in result.stderr
    document = json.loads((output / "run.json").read_text(encoding="utf-8"))
    assert document["ok"] is False
    assert document["failures"][0]["code"] == "no_legal_draw"
    assert document["failures"][0]["round_number"] == 1
    assert document["pairing_diagnostics"][0]["context"]["reason"] == "below_minimum_field_size"
    assert (output / "tournament.db").exists()
    assert (output / "report.html").exists()

    invalid_plan = _write_plan(
        tmp_path / "invalid_e5.toml",
        planned_rounds=1,
        count=4,
        schedule="""[[schedule]]
division = "open"
rounds = "1"
strategy = "king_of_the_hill"
options = { seed = true }
""",
    )
    invalid_target = tmp_path / "invalid.db"
    invalid = _run_cli("prepare", str(invalid_plan), "--database", str(invalid_target))
    assert invalid.returncode == 1
    assert "invalid plan" in invalid.stderr
    assert not invalid_target.exists()
    # Verify the parser still exposes the new strategy options through public imports.
    assert KingOfTheHillOptions(seed=4).seed == 4
