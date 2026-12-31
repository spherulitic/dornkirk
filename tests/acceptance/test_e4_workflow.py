from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from dornkirk.application import (
    Actor,
    ChangeSource,
    TournamentService,
    derive_tournament_plan_view,
)
from dornkirk.domain import (
    GameOutcome,
    RoundStatus,
    TournamentStatus,
)
from dornkirk.simulation import (
    check_tournament_invariants,
    derive_dummy_seed,
    derive_pairing_seed,
    load_scenario_toml,
)
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    load_plan_toml,
    parse_plan_toml,
    plan_digest,
    serialize_plan_json,
)


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _example_plan_path() -> Path:
    return _repository_root() / "examples" / "lab_plan.toml"


def _example_scenario_path() -> Path:
    return _repository_root() / "examples" / "lab_scenario.toml"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "dornkirk.cli", *args],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
        check=False,
    )


def _read_json(path: Path) -> dict[str, Any]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _write_failure_fixture(tmp_path: Path) -> tuple[Path, Path]:
    plan_path = tmp_path / "capacity_failure_plan.toml"
    plan_path.write_text(
        """plan_version = 1

[tournament]
name = "E4 Failure Capacity Lab"
planned_rounds = 4
ruleset = { identifier = "wespa", version = "0.1" }

[[players]]
key = "a"
name = "Alice Example"

[[players]]
key = "b"
name = "Bob Example"

[[players]]
key = "c"
name = "Cara Example"

[[players]]
key = "d"
name = "Dan Example"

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
    scenario_path = tmp_path / "capacity_failure_scenario.toml"
    scenario_path.write_text(
        """scenario_version = 1
master_seed = 1
""",
        encoding="utf-8",
    )
    return plan_path, scenario_path


def test_e4_prepare_real_database_plan_export_and_single_file_handoff(tmp_path: Path) -> None:
    handoff_dir = tmp_path / "handoff"
    handoff_dir.mkdir()
    database_path = handoff_dir / "prepared.db"

    plan = load_plan_toml(_example_plan_path())
    prepared = _run_cli(
        "prepare",
        str(_example_plan_path()),
        "--database",
        str(database_path),
    )
    assert prepared.returncode == 0, prepared.stderr
    assert "Prepared 'Dornkirk Example Lab' in setup stage at version 1" in prepared.stdout
    assert "divisions: 2; players: 6" in prepared.stdout
    assert "effective_plan_exportable: yes" in prepared.stdout
    assert "tournament.prepare by local-director (human)" in prepared.stdout

    with SqliteTournamentRepository.open(database_path) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        history = service.audit_history()
        view = service.get_tournament_plan()

    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 1
    assert tournament.name == "Dornkirk Example Lab"
    assert tournament.planned_rounds == 3
    assert tournament.ruleset.identifier == "wespa"
    assert tournament.ruleset.version == "0.1"
    assert len(history) == 1
    assert history[0].operation == "tournament.prepare"
    assert history[0].actor == Actor("local-director", "Tournament Director")
    assert history[0].source is ChangeSource.HUMAN
    assert "proposal_id" in history[0].details_dict()

    prepared_plan = tournament.prepared_plan
    assert prepared_plan is not None
    assert prepared_plan.plan_version == 1
    assert prepared_plan.canonical_json == serialize_plan_json(plan)
    assert prepared_plan.digest == plan_digest(plan)
    assert set(prepared_plan.division_ids_by_key) == {"division-1", "division-2"}
    assert set(prepared_plan.player_ids_by_key) == {"a1", "a2", "a3", "b1", "b2", "b3"}

    assert view.prepared_plan == prepared_plan
    assert view.effective_plan is not None
    assert view.missing_schedule == ()
    assert view.schedule_complete
    assert [division.name for division in tournament.divisions] == ["Division 1", "Division 2"]
    exported_toml = view.export_toml()
    assert parse_plan_toml(exported_toml) == view.effective_plan
    assert len(view.effective_plan.schedule.entries) == 6

    # Closed database is one portable file; copy/reopen needs no sidecar.
    assert sorted(item.name for item in handoff_dir.iterdir()) == ["prepared.db"]
    copied_path = handoff_dir / "copied.db"
    shutil.copyfile(database_path, copied_path)
    assert sorted(item.name for item in handoff_dir.iterdir()) == ["copied.db", "prepared.db"]
    assert copied_path.read_bytes() == database_path.read_bytes()

    with SqliteTournamentRepository.open(copied_path) as copied_repository:
        copied_service = TournamentService(copied_repository)
        copied_tournament = copied_service.get_tournament()
        copied_history = copied_service.audit_history()
        copied_view = copied_service.get_tournament_plan()
    assert copied_tournament == tournament
    assert copied_history == history
    assert copied_view.prepared_plan == prepared_plan
    assert copied_view.export_toml() == exported_toml


def test_e4_simulation_artifacts_reproducibility_and_valid_batch_workflow(
    tmp_path: Path,
) -> None:
    plan = load_plan_toml(_example_plan_path())
    scenario = load_scenario_toml(_example_scenario_path())

    first_dir = tmp_path / "run-a"
    first = _run_cli(
        "run",
        str(_example_plan_path()),
        str(_example_scenario_path()),
        "--output",
        str(first_dir),
    )
    assert first.returncode == 0, first.stderr
    assert "Simulation completed" in first.stdout
    assert sorted(item.name for item in first_dir.iterdir()) == [
        "report.html",
        "run.json",
        "tournament.db",
    ]

    document = _read_json(first_dir / "run.json")
    assert document["artifact_schema_version"] == 1
    assert document["kind"] == "dornkirk.simulation.run"
    assert document["status"] == "completed"
    assert document["ok"] is True
    summary = document["summary"]
    assert isinstance(summary, dict)
    assert summary["plan_digest"] == plan_digest(plan)
    assert summary["master_seed"] == 20260404
    assert summary["division_count"] == 2
    assert summary["player_count"] == 6
    assert summary["round_count"] == 6
    assert summary["completed_round_count"] == 6
    assert summary["failure_count"] == 0
    assert summary["invariant_violation_count"] == 0
    versions = document["versions"]
    assert isinstance(versions, dict)
    assert versions == {
        "artifact_schema": 1,
        "dummy_algorithm": 1,
        "plan_format": 1,
        "scenario": 1,
        "seed_derivation": 1,
        "simulation_prng": 1,
        "simulation_runner": 1,
        "tournament_schema": 5,
    }
    plan_section = document["plan"]
    assert isinstance(plan_section, dict)
    assert plan_section["digest"] == plan_digest(plan)
    assert plan_section["canonical_json"] == serialize_plan_json(plan)
    assert plan_section["mapping"]["grouping"] == {
        "mode": "rating",
        "group_size": 3,
        "merge_remainder": True,
        "name_prefix": "Division",
    }
    assert document["prepared_plan"]["digest"] == plan_digest(plan)
    assert document["effective_plan"]["digest"] is not None
    assert document["missing_schedule"] == []
    assert document["scenario"]["master_seed"] == 20260404
    assert document["scenario"]["dummy_results"] == {"rating_influence": 0.25}
    assert len(document["scenario"]["scripted_results"]) == 2
    assert document["invariants"] == {"ok": True, "violation_count": 0, "violations": []}
    assert document["failures"] == []
    assert document["pairing_diagnostics"] == []

    # Persisted SQLite tournament, pairings, results, standings, audit and provenance.
    with SqliteTournamentRepository.open(first_dir / "tournament.db") as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        audit = service.audit_history()
        standings = tuple(
            service.get_division_standings(division.id) for division in tournament.divisions
        )
    assert tournament.status is TournamentStatus.COMPLETED
    assert tournament.state_version == len(audit) == len(document["audit_history"])
    assert [division.name for division in tournament.divisions] == ["Division 1", "Division 2"]
    assert len(tournament.divisions[0].players) == 3
    assert len(tournament.divisions[1].players) == 3
    strategies_by_division: list[list[str]] = []
    for division in tournament.divisions:
        division_strategies: list[str] = []
        assert [round_.number for round_ in division.rounds] == [1, 2, 3]
        for round_ in division.rounds:
            assert round_.status is RoundStatus.COMPLETED
            assert len(round_.boards) == 1
            assert len(round_.standalone_outcomes) == 1
            assert round_.standalone_outcomes[0].kind.value == "bye"
            assert round_.standalone_outcomes[0].spread == 100
            provenance = round_.pairing_provenance
            assert provenance is not None
            assert provenance.ruleset.identifier == "wespa"
            assert provenance.ruleset.version == "0.1"
            assert provenance.input_snapshot
            division_strategies.append(provenance.strategy_identifier)
        strategies_by_division.append(division_strategies)
    assert strategies_by_division == [
        ["manual", "seeded_random", "seeded_random"],
        ["round_robin", "round_robin", "round_robin"],
    ]
    # Scripted overrides and dummy results are both present in persisted state.
    prepared = tournament.prepared_plan
    assert prepared is not None
    ids = prepared.player_ids_by_key
    division_one_round_one = tournament.divisions[0].rounds[0]
    assert division_one_round_one.boards[0].players == (ids["a1"], ids["a2"])
    assert division_one_round_one.boards[0].first_player_id == ids["a1"]
    assert division_one_round_one.boards[0].outcome == GameOutcome(500, 320)
    division_two_round_one = tournament.divisions[1].rounds[0]
    assert division_two_round_one.boards[0].outcome == GameOutcome(400, 400)

    recorded = document["recorded_results"]
    assert isinstance(recorded, list) and len(recorded) == 6
    assert sum(item["source"] == "scripted" for item in recorded) == 2
    assert sum(item["source"] == "dummy" for item in recorded) == 4
    assert all(item["source"] != "dummy" or item["seed"] is not None for item in recorded)
    # Derived seeds match pinned derivation functions.
    pairing_seeds = document["seeds"]["pairing"]
    assert isinstance(pairing_seeds, list) and len(pairing_seeds) == 2
    for item in pairing_seeds:
        assert item["seed"] == derive_pairing_seed(20260404, "division-1", item["round_number"])
    dummy_seeds = document["seeds"]["dummy_results"]
    assert isinstance(dummy_seeds, list) and len(dummy_seeds) == 4
    for item in dummy_seeds:
        assert item["derived_seed"] == derive_dummy_seed(
            20260404,
            division_key=item["division_key"],
            round_number=item["round_number"],
            board_number=item["board_number"],
            player_1_id=item["player_1_id"],
            player_2_id=item["player_2_id"],
        )

    # JSON divisions/rounds include orientation, byes, provenance and outcomes.
    divisions_json = document["divisions"]
    assert isinstance(divisions_json, list) and len(divisions_json) == 2
    for division_json in divisions_json:
        assert division_json["division_key"] in {"division-1", "division-2"}
        assert len(division_json["players"]) == 3
        for round_json in division_json["rounds"]:
            assert len(round_json["byes"]) == 1
            board = round_json["boards"][0]
            assert board["first_player_id"] in board["players"]
            assert board["outcome"]["kind"] == "game"
            provenance_json = round_json["pairing_provenance"]
            assert provenance_json["input_snapshot"]
            assert len(provenance_json["input_snapshot_sha256"]) == 64
    assert len(document["standings"]) == 2
    for standings_json, persisted_standings in zip(document["standings"], standings, strict=True):
        assert len(standings_json["rows"]) == 3
        assert sum(row["byes"] for row in standings_json["rows"]) == 3
        assert [row["player_name"] for row in standings_json["rows"]] == [
            row.player_name for row in persisted_standings.rows
        ]
    assert [entry["operation"] for entry in document["audit_history"]].count("round.pair") == 6
    assert document["audit_history"][0]["operation"] == "tournament.prepare"
    assert document["audit_history"][-1]["operation"] == "tournament.complete"
    assert all(entry["source"] == "automated" for entry in document["audit_history"])
    assert all("proposal_id" in entry["details"] for entry in document["audit_history"])

    html_text = (first_dir / "report.html").read_text(encoding="utf-8")
    assert html_text.startswith("<!DOCTYPE html>")
    assert "<style>" in html_text
    assert "<script" not in html_text
    assert "http://" not in html_text and "https://" not in html_text
    for text in (
        "Dornkirk Example Lab",
        "Summary",
        "Plan and participants",
        "Rounds, pairings, and results",
        "Standings",
        "Pairing provenance",
        "Audit history",
        "Invariant checks",
    ):
        assert text in html_text

    # Same seed reproduces identical JSON/HTML and identical logical SQLite state.
    second_dir = tmp_path / "run-b"
    second = _run_cli(
        "run",
        str(_example_plan_path()),
        str(_example_scenario_path()),
        "--output",
        str(second_dir),
    )
    assert second.returncode == 0, second.stderr
    assert (first_dir / "run.json").read_bytes() == (second_dir / "run.json").read_bytes()
    assert (first_dir / "report.html").read_bytes() == (second_dir / "report.html").read_bytes()
    with (
        SqliteTournamentRepository.open(first_dir / "tournament.db") as repo_one,
        SqliteTournamentRepository.open(second_dir / "tournament.db") as repo_two,
    ):
        service_one = TournamentService(repo_one)
        service_two = TournamentService(repo_two)
        assert service_one.get_tournament() == service_two.get_tournament()
        assert service_one.audit_history() == service_two.audit_history()
        assert [
            service_one.get_division_standings(division.id)
            for division in service_one.get_tournament().divisions
        ] == [
            service_two.get_division_standings(division.id)
            for division in service_two.get_tournament().divisions
        ]

    # Valid batch: separate seed directories, seed override, deterministic summary.
    batch_dir = tmp_path / "valid-batch"
    batch = _run_cli(
        "batch",
        str(_example_plan_path()),
        str(_example_scenario_path()),
        "--seeds",
        "20260404,7",
        "--output",
        str(batch_dir),
    )
    assert batch.returncode == 0, batch.stderr
    assert "Batch completed" in batch.stdout
    assert "2 completed, 0 failed" in batch.stdout
    assert sorted(item.name for item in batch_dir.iterdir()) == [
        "batch.json",
        "batch_report.html",
        "seed-20260404",
        "seed-7",
    ]
    batch_document = _read_json(batch_dir / "batch.json")
    assert batch_document["artifact_schema_version"] == 1
    assert batch_document["kind"] == "dornkirk.simulation.batch"
    assert batch_document["status"] == "completed"
    assert batch_document["ok"] is True
    assert batch_document["requested_seeds"] == [20260404, 7]
    assert batch_document["counts"] == {"requested": 2, "completed": 2, "failed": 0}
    assert batch_document["plan"]["digest"] == plan_digest(plan)
    assert batch_document["scenario"]["master_seed"] == scenario.master_seed
    assert len(batch_document["runs"]) == 2
    assert [run["seed"] for run in batch_document["runs"]] == [20260404, 7]
    assert all(run["ok"] for run in batch_document["runs"])
    assert all(run["failures"] == [] for run in batch_document["runs"])
    for seed in (20260404, 7):
        seed_dir = batch_dir / f"seed-{seed}"
        assert sorted(item.name for item in seed_dir.iterdir()) == [
            "report.html",
            "run.json",
            "tournament.db",
        ]
        seed_document = _read_json(seed_dir / "run.json")
        assert seed_document["scenario"]["master_seed"] == seed
        assert seed_document["scenario"]["dummy_results"] == {"rating_influence": 0.25}
        assert len(seed_document["scenario"]["scripted_results"]) == 2
        with SqliteTournamentRepository.open(seed_dir / "tournament.db") as repository:
            tournament = TournamentService(repository).get_tournament()
        assert tournament.status is TournamentStatus.COMPLETED
    # Requested seed equal to the authored master seed reproduces the same run exactly.
    assert (batch_dir / "seed-20260404" / "run.json").read_bytes() == (
        first_dir / "run.json"
    ).read_bytes()
    assert (batch_dir / "seed-20260404" / "report.html").read_bytes() == (
        first_dir / "report.html"
    ).read_bytes()
    assert (batch_dir / "seed-7" / "run.json").read_bytes() != (first_dir / "run.json").read_bytes()
    batch_html = (batch_dir / "batch_report.html").read_text(encoding="utf-8")
    assert 'href="seed-7/report.html"' in batch_html


def test_e4_failure_batch_is_reproducible_continues_and_does_not_bypass_validation(
    tmp_path: Path,
) -> None:
    plan_path, scenario_path = _write_failure_fixture(tmp_path)
    plan = load_plan_toml(plan_path)
    batch_dir = tmp_path / "failure-batch"

    batch = _run_cli(
        "batch",
        str(plan_path),
        str(scenario_path),
        "--seeds",
        "1-3",
        "--output",
        str(batch_dir),
    )
    assert batch.returncode == 1
    assert "Batch failed" in batch.stdout
    assert "3 seed(s): 0 completed, 3 failed" in batch.stdout
    assert batch.stderr.count("FAILED") == 3
    assert "round=4" in batch.stderr

    document = _read_json(batch_dir / "batch.json")
    assert document["status"] == "failed"
    assert document["ok"] is False
    assert document["requested_seeds"] == [1, 2, 3]
    assert document["counts"] == {"requested": 3, "completed": 0, "failed": 3}
    runs = document["runs"]
    assert isinstance(runs, list) and len(runs) == 3
    assert [run["seed"] for run in runs] == [1, 2, 3]

    for run_record in runs:
        seed = run_record["seed"]
        seed_dir = batch_dir / f"seed-{seed}"
        assert run_record["status"] == "failed"
        assert run_record["ok"] is False
        assert run_record["master_seed"] == seed
        assert run_record["output_directory"] == f"seed-{seed}"
        assert run_record["database_path"] == f"seed-{seed}/tournament.db"
        assert run_record["run_json_path"] == f"seed-{seed}/run.json"
        assert run_record["report_html_path"] == f"seed-{seed}/report.html"
        assert run_record["failure_count"] == 1
        assert (seed_dir / "tournament.db").exists()
        assert (seed_dir / "run.json").exists()
        assert (seed_dir / "report.html").exists()

        failure = run_record["failures"][0]
        assert failure["phase"] == "pairing"
        assert failure["operation"] == "pair_round"
        assert failure["code"] == "unsupported_round_number"
        assert failure["master_seed"] == seed
        assert failure["division_key"] == "open"
        assert failure["round_number"] == 4
        assert failure["board_number"] is None
        assert failure["diagnostics"][0]["code"] == "unsupported_round_number"
        assert failure["diagnostics"][0]["context"] == {
            "eligible_player_count": 4,
            "max_supported_rounds": 3,
            "round_number": 4,
            "strategy": "round_robin",
        }

        run_document = _read_json(seed_dir / "run.json")
        assert run_document["status"] == "failed"
        assert run_document["ok"] is False
        assert run_document["summary"]["tournament_status"] == "in_progress"
        assert len(run_document["pairing_diagnostics"]) == 1
        round_four = run_document["divisions"][0]["rounds"][-1]
        assert round_four["round_number"] == 4
        assert round_four["status"] == "draft"
        assert round_four["pairing_provenance"] is None
        assert round_four["boards"] == []
        assert "VIOLATIONS" not in (seed_dir / "report.html").read_text(encoding="utf-8")

        with SqliteTournamentRepository.open(seed_dir / "tournament.db") as repository:
            service = TournamentService(repository)
            tournament = service.get_tournament()
            audit = service.audit_history()
            view = derive_tournament_plan_view(tournament)
        assert tournament.status is TournamentStatus.IN_PROGRESS
        assert tournament.state_version == len(audit)
        rounds = tournament.divisions[0].rounds
        assert [round_.status for round_ in rounds] == [
            RoundStatus.COMPLETED,
            RoundStatus.COMPLETED,
            RoundStatus.COMPLETED,
            RoundStatus.DRAFT,
        ]
        assert all(round_.pairing_provenance is not None for round_ in rounds[:3])
        assert rounds[3].pairing_provenance is None
        assert rounds[3].boards == ()
        assert audit[-1].operation == "round.create"
        assert [entry for entry in audit if entry.operation == "round.pair"] and all(
            entry.operation != "round.pair" or entry.version < tournament.state_version
            for entry in audit
        )
        assert all("proposal_id" in entry.details_dict() for entry in audit)
        assert view.missing_schedule == ()
        # Validation was not bypassed and no malformed partial state was persisted.
        assert (
            check_tournament_invariants(
                tournament,
                plan=plan,
                division_keys={
                    tournament.divisions[0].id: "open",
                },
                require_pairing_provenance=False,
            )
            == ()
        )

    batch_html = (batch_dir / "batch_report.html").read_text(encoding="utf-8")
    assert "unsupported_round_number" in batch_html
    assert 'href="seed-1/report.html"' in batch_html
    assert 'href="seed-3/run.json"' in batch_html
    assert sorted(item.name for item in batch_dir.iterdir()) == [
        "batch.json",
        "batch_report.html",
        "seed-1",
        "seed-2",
        "seed-3",
    ]


def test_e4_output_and_target_safety_refuses_existing_paths(tmp_path: Path) -> None:
    # Existing prepare target is refused and unchanged.
    existing_target = tmp_path / "existing.db"
    existing_target.write_bytes(b"keep-db")
    prepare = _run_cli(
        "prepare",
        str(_example_plan_path()),
        "--database",
        str(existing_target),
    )
    assert prepare.returncode == 1
    assert "refusing to overwrite existing target" in prepare.stderr
    assert existing_target.read_bytes() == b"keep-db"

    # Existing non-empty run output directory is refused and unchanged.
    existing_output = tmp_path / "existing-output"
    existing_output.mkdir()
    (existing_output / "keep.txt").write_text("keep", encoding="utf-8")
    run = _run_cli(
        "run",
        str(_example_plan_path()),
        str(_example_scenario_path()),
        "--output",
        str(existing_output),
    )
    assert run.returncode == 1
    assert "not empty" in run.stderr
    assert sorted(item.name for item in existing_output.iterdir()) == ["keep.txt"]
    assert (existing_output / "keep.txt").read_text(encoding="utf-8") == "keep"

    # Existing non-empty batch root is refused and unchanged.
    batch = _run_cli(
        "batch",
        str(_example_plan_path()),
        str(_example_scenario_path()),
        "--seeds",
        "1-2",
        "--output",
        str(existing_output),
    )
    assert batch.returncode == 1
    assert "not empty" in batch.stderr
    assert sorted(item.name for item in existing_output.iterdir()) == ["keep.txt"]

    # Example files are valid plan/scenario inputs and execute through the CLI.
    assert load_plan_toml(_example_plan_path()).name == "Dornkirk Example Lab"
    assert load_scenario_toml(_example_scenario_path()).master_seed == 20260404
