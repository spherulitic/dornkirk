from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from uuid import UUID

import pytest

from dornkirk.application import (
    DiagnosticCode,
    JsonObject,
    TournamentNotFoundError,
    TournamentService,
    derive_tournament_plan_view,
)
from dornkirk.domain import (
    DivisionId,
    PlayerId,
    RoundStatus,
    TournamentId,
    TournamentStatus,
)
from dornkirk.pairing import Diagnostic
from dornkirk.simulation import (
    RUN_ARTIFACT_SCHEMA_VERSION,
    ArtifactOutputError,
    PairingSeedSource,
    SimulationResultSource,
    SimulationRunStatus,
    SimulationScenario,
    artifact_json_value,
    build_run_artifact,
    load_scenario_toml,
    parse_scenario_toml,
    prepare_output_directory,
    render_run_html,
    render_run_report_html,
    run_artifact_to_json,
    run_simulation,
    run_simulation_to_artifacts,
    serialize_run_json,
    write_run_artifacts,
)
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    ROUND_ROBIN_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    PlanPlayer,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    TournamentPlan,
    load_plan_toml,
    plan_digest,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _example_plan() -> TournamentPlan:
    return load_plan_toml(_repository_root() / "examples" / "lab_plan.toml")


def _example_scenario() -> SimulationScenario:
    return load_scenario_toml(_repository_root() / "examples" / "lab_scenario.toml")


def _one_round_plan(
    *,
    keys: tuple[str, ...] = ("a", "b", "c", "d"),
    strategy_entries: tuple[ScheduleEntry, ...] | None = None,
) -> TournamentPlan:
    players = tuple(
        PlanPlayer(key, PlanPlayerDetails(key.upper(), rating=1800 - index * 100))
        for index, key in enumerate(keys)
    )
    schedule = ScheduleConfig(
        entries=(
            strategy_entries
            if strategy_entries is not None
            else (
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                    strategy=ROUND_ROBIN_STRATEGY,
                    options=RoundRobinOptions(),
                ),
            )
        )
    )
    return TournamentPlan(
        name="Artifact Lab",
        planned_rounds=1,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=players,
        grouping=ExplicitGroupingConfig(divisions=(ExplicitDivisionConfig("open", "Open", keys),)),
        schedule=schedule,
    )


def test_artifact_json_value_converts_standard_and_dornkirk_values_deterministically() -> None:
    class ExampleEnum(StrEnum):
        VALUE = "value"

    sample = {
        "z": UUID("00000000-0000-0000-0000-000000000001"),
        "a": (
            TournamentId(UUID(int=2)),
            DivisionId(UUID(int=3)),
            PlayerId(UUID(int=4)),
        ),
        "enum": ExampleEnum.VALUE,
        "decimal": Decimal("1.5"),
        "time": datetime(2020, 1, 1, 12, 0, tzinfo=UTC),
        "mapping": MappingProxyType({"b": 2, "a": 1}),
        "set": {2, 1},
        "diagnostic": Diagnostic(
            DiagnosticCode.UNSUPPORTED_ROUND_NUMBER,
            "broken",
            MappingProxyType({"round_number": 4}),
        ),
    }

    converted = artifact_json_value(sample)
    assert converted == artifact_json_value(dict(reversed(list(sample.items()))))
    assert converted == {
        "a": [
            "00000000-0000-0000-0000-000000000002",
            "00000000-0000-0000-0000-000000000003",
            "00000000-0000-0000-0000-000000000004",
        ],
        "decimal": "1.5",
        "diagnostic": {
            "code": "unsupported_round_number",
            "context": {"round_number": 4},
            "message": "broken",
        },
        "enum": "value",
        "mapping": {"a": 1, "b": 2},
        "set": [1, 2],
        "time": "2020-01-01T12:00:00+00:00",
        "z": "00000000-0000-0000-0000-000000000001",
    }
    with pytest.raises(ValueError, match="non-finite"):
        artifact_json_value(float("nan"))
    with pytest.raises(TypeError, match="cannot convert"):
        artifact_json_value(object())


def test_run_and_artifact_generation_contains_required_evidence(tmp_path: Path) -> None:
    plan = _example_plan()
    scenario = _example_scenario()
    output = tmp_path / "run"

    artifacts = run_simulation_to_artifacts(plan, scenario, output)
    result = artifacts.result
    assert result.status is SimulationRunStatus.COMPLETED
    assert result.ok
    assert artifacts.database_path == output / "tournament.db"
    assert artifacts.run_json_path == output / "run.json"
    assert artifacts.report_html_path == output / "report.html"
    assert sorted(item.name for item in output.iterdir()) == [
        "report.html",
        "run.json",
        "tournament.db",
    ]

    with SqliteTournamentRepository.open(artifacts.database_path) as repository:
        service = TournamentService(repository)
        persisted = service.get_tournament()
        audit = service.audit_history()
        standings = tuple(
            service.get_division_standings(division.id) for division in persisted.divisions
        )
    assert persisted.status is TournamentStatus.COMPLETED
    assert persisted == result.tournament
    assert audit == result.audit_history
    assert standings == result.standings

    text = artifacts.run_json_path.read_text(encoding="utf-8")
    assert text.endswith("\n")
    document = json.loads(text)
    assert document == build_run_artifact(result)
    assert document["artifact_schema_version"] == RUN_ARTIFACT_SCHEMA_VERSION == 1
    assert document["kind"] == "dornkirk.simulation.run"
    assert document["status"] == "completed"
    assert document["ok"] is True
    assert document["summary"]["plan_digest"] == plan_digest(plan)
    assert document["summary"]["state_version"] == persisted.state_version
    assert document["summary"]["completed_round_count"] == 6
    assert document["versions"] == {
        "artifact_schema": 1,
        "dummy_algorithm": 1,
        "plan_format": 1,
        "scenario": 1,
        "seed_derivation": 1,
        "simulation_prng": 1,
        "simulation_runner": 1,
        "tournament_schema": 5,
    }
    assert document["ruleset"] == {"identifier": "wespa", "version": "0.1"}
    assert document["plan"]["digest"] == plan_digest(plan)
    assert document["plan"]["canonical_json"]
    assert document["plan"]["mapping"]["grouping"]["mode"] == "rating"
    assert len(document["plan"]["resolved"]["divisions"]) == 2
    assert len(document["plan"]["resolved"]["schedule"]) == 2
    assert document["scenario"]["master_seed"] == 20260404
    assert document["scenario"]["dummy_results"] == {"rating_influence": 0.25}
    assert len(document["scenario"]["scripted_results"]) == 2

    # Prepared and effective plan provenance/schedule are present.
    assert document["prepared_plan"]["digest"] == plan_digest(plan)
    assert document["prepared_plan"]["division_ids_by_key"].keys() == {"division-1", "division-2"}
    view = derive_tournament_plan_view(result.tournament)
    assert view.effective_plan is not None
    assert document["effective_plan"]["digest"] == plan_digest(view.effective_plan)
    assert document["missing_schedule"] == []
    assert len(document["schedule"]) == 2
    assert all(len(schedule["rounds"]) == 3 for schedule in document["schedule"])

    # Divisions, players, rounds, boards, orientation, byes, provenance.
    divisions = document["divisions"]
    assert [division["division_key"] for division in divisions] == ["division-1", "division-2"]
    assert all(len(division["players"]) == 3 for division in divisions)
    for division in divisions:
        assert len(division["rounds"]) == 3
        for round_ in division["rounds"]:
            assert round_["status"] == "completed"
            assert round_["participants"] is not None
            assert len(round_["boards"]) == 1
            assert len(round_["standalone_outcomes"]) == 1
            assert len(round_["byes"]) == 1
            board = round_["boards"][0]
            assert board["first_player_id"] in board["players"]
            assert board["outcome"]["kind"] == "game"
            provenance = round_["pairing_provenance"]
            assert provenance["ruleset"] == {"identifier": "wespa", "version": "0.1"}
            assert provenance["strategy_identifier"] in {
                "manual",
                "seeded_random",
                "round_robin",
            }
            assert provenance["input_snapshot"]
            assert len(provenance["input_snapshot_sha256"]) == 64
    strategies_by_division = [
        [round_["pairing_provenance"]["strategy_identifier"] for round_ in division["rounds"]]
        for division in divisions
    ]
    assert strategies_by_division == [
        ["manual", "seeded_random", "seeded_random"],
        ["round_robin", "round_robin", "round_robin"],
    ]

    # Scripted and dummy results, derived pairing seeds and dummy seeds.
    recorded = document["recorded_results"]
    assert len(recorded) == 6
    assert sum(item["source"] == "scripted" for item in recorded) == 2
    assert sum(item["source"] == "dummy" for item in recorded) == 4
    scripted_results = [
        item for item in recorded if item["source"] == SimulationResultSource.SCRIPTED.value
    ]
    assert {
        (item["division_key"], item["round_number"], item["board_number"])
        for item in scripted_results
    } == {
        ("division-1", 1, 1),
        ("division-2", 1, 1),
    }
    assert all(item["seed"] is None for item in scripted_results)
    dummy_results = [
        item for item in recorded if item["source"] == SimulationResultSource.DUMMY.value
    ]
    assert all(item["seed"] is not None for item in dummy_results)
    assert document["seeds"]["master_seed"] == 20260404
    assert len(document["seeds"]["pairing"]) == 2
    assert all(
        item["strategy_identifier"] == "seeded_random"
        and item["source"] == PairingSeedSource.DERIVED.value
        for item in document["seeds"]["pairing"]
    )
    assert len(document["seeds"]["dummy_results"]) == 4
    assert all(
        item["derived_seed"] == recorded_item["seed"]
        for item, recorded_item in zip(
            document["seeds"]["dummy_results"], dummy_results, strict=True
        )
    )

    # Standings, audit history, invariants, proposals.
    assert len(document["standings"]) == 2
    for standings_section, expected_standings in zip(document["standings"], standings, strict=True):
        assert standings_section["division_key"] is not None
        assert len(standings_section["rows"]) == len(expected_standings.rows)
        assert standings_section["rows"][0]["rank"] == expected_standings.rows[0].rank
        assert standings_section["rows"][0]["points"] == str(expected_standings.rows[0].points)
        assert standings_section["rows"][0]["spread"] == expected_standings.rows[0].spread
        assert sum(row["byes"] for row in standings_section["rows"]) == 3
    assert len(document["audit_history"]) == persisted.state_version
    assert document["audit_history"][0]["operation"] == "tournament.prepare"
    assert document["audit_history"][0]["actor"] == {
        "identifier": "simulation-runner",
        "display_name": "Deterministic Simulation Runner",
    }
    assert document["audit_history"][0]["source"] == "automated"
    assert all("proposal_id" in entry["details"] for entry in document["audit_history"])
    assert document["invariants"] == {"ok": True, "violation_count": 0, "violations": []}
    assert document["failures"] == []
    assert document["pairing_diagnostics"] == []
    assert len(document["executed_proposals"]) == persisted.state_version

    html_text = artifacts.report_html_path.read_text(encoding="utf-8")
    assert html_text == render_run_report_html(result)
    assert html_text == render_run_html(document)
    assert html_text.startswith("<!DOCTYPE html>")
    assert "<style>" in html_text
    assert "http://" not in html_text and "https://" not in html_text
    assert "<script" not in html_text
    for heading in (
        "Summary",
        "Plan and participants",
        "Rounds, pairings, and results",
        "Standings",
        "Audit history",
        "Diagnostic",
        "Invariant checks",
        "Dornkirk Example Lab",
        "Pairing provenance",
    ):
        assert heading in html_text


def test_same_inputs_produce_identical_artifacts_and_logical_database_state(tmp_path: Path) -> None:
    plan = _example_plan()
    scenario = _example_scenario()
    first = run_simulation_to_artifacts(plan, scenario, tmp_path / "first")
    second = run_simulation_to_artifacts(plan, scenario, tmp_path / "second")

    assert first.run_json_path.read_bytes() == second.run_json_path.read_bytes()
    assert first.report_html_path.read_bytes() == second.report_html_path.read_bytes()
    assert first.result.tournament == second.result.tournament
    assert first.result.audit_history == second.result.audit_history
    assert first.result.game_results == second.result.game_results
    assert first.result.pairing_seeds == second.result.pairing_seeds
    assert first.result.dummy_inputs == second.result.dummy_inputs
    assert first.result.standings == second.result.standings
    assert serialize_run_json(first.result) == first.run_json_path.read_text(encoding="utf-8")
    assert run_artifact_to_json(build_run_artifact(first.result)) == first.run_json_path.read_text(
        encoding="utf-8"
    )
    assert first.database_path is not None and second.database_path is not None
    with (
        SqliteTournamentRepository.open(first.database_path) as repo_one,
        SqliteTournamentRepository.open(second.database_path) as repo_two,
    ):
        assert repo_one.get() == repo_two.get()
        assert repo_one.audit_history() == repo_two.audit_history()


def test_pre_prepare_scenario_failure_writes_json_html_and_valid_empty_database(
    tmp_path: Path,
) -> None:
    scenario = parse_scenario_toml(
        """
scenario_version = 1
master_seed = 7

[[scripted_results]]
division = "missing"
round = 1
board = 1
score_1 = 1
score_2 = 2
"""
    )
    artifacts = run_simulation_to_artifacts(_example_plan(), scenario, tmp_path / "failed")

    assert artifacts.result.status is SimulationRunStatus.FAILED
    assert artifacts.result.tournament is None
    assert artifacts.database_path is not None and artifacts.database_path.exists()
    with (
        SqliteTournamentRepository.open(artifacts.database_path) as repository,
        pytest.raises(TournamentNotFoundError),
    ):
        repository.get()
    document = json.loads(artifacts.run_json_path.read_text(encoding="utf-8"))
    assert document["status"] == "failed"
    assert document["ok"] is False
    assert document["summary"]["tournament_id"] is None
    assert document["summary"]["division_count"] == 0
    assert document["divisions"] == []
    assert document["standings"] == []
    assert document["failures"] == [
        {
            "board_number": 1,
            "code": "invalid_scripted_target",
            "context": {
                "field": "scripted_results",
                "reason": "unknown_division",
                "scenario_index": 0,
            },
            "diagnostics": [],
            "division_key": "missing",
            "error_type": "dornkirk.simulation.errors.ScenarioValidationError",
            "master_seed": 7,
            "message": "Scripted result 0 targets unknown division 'missing'.",
            "operation": "validate_scenario",
            "phase": "scenario",
            "round_number": 1,
            "seed": None,
        }
    ]
    html_text = artifacts.report_html_path.read_text(encoding="utf-8")
    assert "No division/player state was recorded." in html_text
    assert "unknown_division" in html_text or "missing" in html_text
    assert "VIOLATIONS" not in html_text


def test_missing_scripted_board_failure_is_safe_partial_artifact(tmp_path: Path) -> None:
    plan = _one_round_plan(keys=("a", "b", "c"))
    # Three-player round robin still produces board 1 plus a rotating bye.
    scenario = parse_scenario_toml(
        """
scenario_version = 1
master_seed = 11

[[scripted_results]]
division = "open"
round = 1
board = 99
score_1 = 500
score_2 = 100
"""
    )
    artifacts = run_simulation_to_artifacts(plan, scenario, tmp_path / "partial")
    assert artifacts.result.status is SimulationRunStatus.FAILED
    document = json.loads(artifacts.run_json_path.read_text(encoding="utf-8"))
    assert document["status"] == "failed"
    assert document["summary"]["tournament_status"] == "in_progress"
    failure = document["failures"][0]
    assert failure["phase"] == "result"
    assert failure["operation"] == "record_game_result"
    assert failure["error_type"] == "dornkirk.domain.errors.BoardNotFoundError"
    assert failure["division_key"] == "open"
    assert failure["round_number"] == 1
    assert failure["board_number"] == 99
    assert failure["master_seed"] == 11
    assert document["recorded_results"] == []
    assert document["invariants"] == {"ok": True, "violation_count": 0, "violations": []}
    rounds = document["divisions"][0]["rounds"]
    assert rounds[0]["status"] == "in_progress"
    assert all(board["outcome"] is None for board in rounds[0]["boards"])
    assert document["audit_history"][-1]["operation"] == "round.start"
    assert all(entry["operation"] != "result.game.record" for entry in document["audit_history"])
    # Standings can still be derived for the partial tournament.
    assert len(document["standings"]) == 1
    assert artifacts.database_path is not None
    with SqliteTournamentRepository.open(artifacts.database_path) as repository:
        persisted = repository.get()
    assert persisted == artifacts.result.tournament
    assert persisted.divisions[0].rounds[0].status is RoundStatus.IN_PROGRESS


def test_output_directory_safety_refuses_existing_files_and_nonempty_paths(tmp_path: Path) -> None:
    existing_file = tmp_path / "existing-file"
    existing_file.write_text("keep", encoding="utf-8")
    with pytest.raises(ArtifactOutputError, match="not a directory"):
        prepare_output_directory(existing_file)
    assert existing_file.read_text(encoding="utf-8") == "keep"

    nonempty = tmp_path / "nonempty"
    nonempty.mkdir()
    (nonempty / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ArtifactOutputError, match="not empty"):
        prepare_output_directory(nonempty)
    assert sorted(item.name for item in nonempty.iterdir()) == ["keep.txt"]
    assert (nonempty / "keep.txt").read_text(encoding="utf-8") == "keep"

    plan = _example_plan()
    scenario = _example_scenario()
    with pytest.raises(ArtifactOutputError, match="not empty"):
        run_simulation_to_artifacts(plan, scenario, nonempty)
    assert sorted(item.name for item in nonempty.iterdir()) == ["keep.txt"]

    empty = tmp_path / "empty"
    empty.mkdir()
    artifacts = run_simulation_to_artifacts(plan, scenario, empty)
    assert artifacts.output_directory == empty
    assert sorted(item.name for item in empty.iterdir()) == [
        "report.html",
        "run.json",
        "tournament.db",
    ]

    # Low-level write helper refuses overwriting existing JSON/HTML artifacts.
    result = run_simulation(plan, scenario)
    with pytest.raises(ArtifactOutputError, match="refusing to overwrite"):
        write_run_artifacts(result, empty)
    with pytest.raises(ArtifactOutputError, match="not a directory"):
        write_run_artifacts(result, existing_file)


def test_failure_artifact_helpers_handle_missing_tournament(tmp_path: Path) -> None:
    scenario = parse_scenario_toml(
        """
scenario_version = 1
master_seed = 5

[[scripted_results]]
division = "nope"
round = 1
board = 1
score_1 = 1
score_2 = 2
"""
    )
    result = run_simulation(_example_plan(), scenario)
    artifact: JsonObject = build_run_artifact(result)
    assert artifact["status"] == "failed"
    assert artifact["divisions"] == []
    assert artifact["standings"] == []
    plan_section = artifact["plan"]
    assert isinstance(plan_section, dict)
    assert plan_section["digest"] == plan_digest(_example_plan())
    assert "scenario" in artifact
    html_text = render_run_report_html(result)
    assert "No rounds were played." in html_text
    assert "No standings were derived." in html_text
    assert "No failures were recorded." not in html_text
    written = write_run_artifacts(result, tmp_path / "manual")
    assert written.run_json_path.exists()
    assert written.report_html_path.exists()
    parsed = json.loads(written.run_json_path.read_text(encoding="utf-8"))
    assert parsed["failures"][0]["code"] == "invalid_scripted_target"
