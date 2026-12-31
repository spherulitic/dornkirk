from __future__ import annotations

import json
from pathlib import Path

import pytest

from dornkirk.application import TournamentService
from dornkirk.domain import RoundStatus, TournamentStatus
from dornkirk.simulation import (
    BATCH_ARTIFACT_SCHEMA_VERSION,
    ArtifactOutputError,
    SimulationRunStatus,
    SimulationScenario,
    batch_artifact_to_json,
    build_batch_artifact,
    check_tournament_invariants,
    load_scenario_toml,
    parse_scenario_toml,
    parse_seed_spec,
    run_batch,
    run_simulation_to_artifacts,
)
from dornkirk.simulation.batch import render_batch_html
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    PlanPlayer,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    SeededRandomOptions,
    TournamentPlan,
    load_plan_toml,
    parse_plan_toml,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _example_plan() -> TournamentPlan:
    return load_plan_toml(_repository_root() / "examples" / "lab_plan.toml")


def _example_scenario() -> SimulationScenario:
    return load_scenario_toml(_repository_root() / "examples" / "lab_scenario.toml")


_FAILURE_PLAN = """plan_version = 1

[tournament]
name = "Batch Failure Lab"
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
"""

_FAILURE_SCENARIO = """scenario_version = 1
master_seed = 1
"""


def _failure_plan() -> TournamentPlan:
    return parse_plan_toml(_FAILURE_PLAN)


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("1", (1,)),
        ("1,2,3", (1, 2, 3)),
        ("1-5", (1, 2, 3, 4, 5)),
        ("1-2, 4, 6-7", (1, 2, 4, 6, 7)),
        ("-2,0,2", (-2, 0, 2)),
        ("-3--1", (-3, -2, -1)),
    ],
)
def test_parse_seed_spec_accepts_lists_and_inclusive_ranges(
    spec: str, expected: tuple[int, ...]
) -> None:
    assert parse_seed_spec(spec) == expected


@pytest.mark.parametrize(
    ("spec", "fragment"),
    [
        ("", "non-empty"),
        ("  ", "non-empty"),
        ("1,,2", "empty item"),
        ("abc", "invalid seed item"),
        ("5-1", "exceeds end"),
        ("1-2-3", "invalid seed item"),
        ("1,2,1", "duplicate seed"),
    ],
)
def test_parse_seed_spec_rejects_invalid_specs(spec: str, fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        parse_seed_spec(spec)


def test_batch_runs_each_seed_separately_with_summary_and_links(tmp_path: Path) -> None:
    plan = _example_plan()
    scenario = _example_scenario()
    root = tmp_path / "batch"

    batch = run_batch(plan, scenario, (1, 2), root)
    assert batch.ok
    assert batch.completed_count == 2
    assert batch.failed_count == 0
    assert batch.requested_seeds == (1, 2)
    assert batch.batch_json_path == root / "batch.json"
    assert batch.batch_html_path == root / "batch_report.html"
    assert sorted(item.name for item in root.iterdir()) == [
        "batch.json",
        "batch_report.html",
        "seed-1",
        "seed-2",
    ]
    for seed in (1, 2):
        seed_dir = root / f"seed-{seed}"
        assert sorted(item.name for item in seed_dir.iterdir()) == [
            "report.html",
            "run.json",
            "tournament.db",
        ]

    document = json.loads(batch.batch_json_path.read_text(encoding="utf-8"))
    assert document == build_batch_artifact(plan, scenario, batch.runs, root)
    assert document["artifact_schema_version"] == BATCH_ARTIFACT_SCHEMA_VERSION == 1
    assert document["kind"] == "dornkirk.simulation.batch"
    assert document["status"] == "completed"
    assert document["ok"] is True
    assert document["requested_seeds"] == [1, 2]
    assert document["counts"] == {"requested": 2, "completed": 2, "failed": 0}
    assert "master_seed" in document["master_seed_policy"]
    assert document["plan"]["name"] == "Dornkirk Example Lab"
    assert document["scenario"]["master_seed"] == 20260404
    assert document["versions"]["batch_artifact_schema"] == 1
    assert len(document["runs"]) == 2

    for run_record, seed in zip(document["runs"], (1, 2), strict=True):
        assert run_record["seed"] == seed
        assert run_record["master_seed"] == seed
        assert run_record["status"] == "completed"
        assert run_record["ok"] is True
        assert run_record["output_directory"] == f"seed-{seed}"
        assert run_record["database_path"] == f"seed-{seed}/tournament.db"
        assert run_record["run_json_path"] == f"seed-{seed}/run.json"
        assert run_record["report_html_path"] == f"seed-{seed}/report.html"
        assert run_record["failure_count"] == 0
        assert run_record["failures"] == []
        assert run_record["tournament_status"] == "completed"
        assert (root / run_record["database_path"]).exists()
        run_document = json.loads((root / run_record["run_json_path"]).read_text(encoding="utf-8"))
        assert run_document["ok"] is True
        assert run_document["seeds"]["master_seed"] == seed
        assert run_document["scenario"]["master_seed"] == seed
        # Seed override changes master_seed only; dummy/scripted config is preserved.
        assert run_document["scenario"]["dummy_results"] == {"rating_influence": 0.25}
        assert len(run_document["scenario"]["scripted_results"]) == 2
        with SqliteTournamentRepository.open(root / run_record["database_path"]) as repository:
            tournament = TournamentService(repository).get_tournament()
        assert tournament.status is TournamentStatus.COMPLETED

    # Different seeds produce different derived seeds while preserving structure.
    first_run = json.loads((root / "seed-1" / "run.json").read_text(encoding="utf-8"))
    second_run = json.loads((root / "seed-2" / "run.json").read_text(encoding="utf-8"))
    assert first_run["seeds"]["dummy_results"] != second_run["seeds"]["dummy_results"]
    assert first_run["seeds"]["pairing"] != second_run["seeds"]["pairing"]

    html_text = batch.batch_html_path.read_text(encoding="utf-8")
    assert html_text == render_batch_html(document)
    assert html_text.startswith("<!DOCTYPE html>")
    assert "<style>" in html_text
    assert "<script" not in html_text
    assert "http://" not in html_text and "https://" not in html_text
    assert 'href="seed-1/report.html"' in html_text
    assert 'href="seed-2/run.json"' in html_text


def test_batch_summary_is_deterministic_across_output_roots(tmp_path: Path) -> None:
    plan = _example_plan()
    scenario = _example_scenario()
    first = run_batch(plan, scenario, (3, 4), tmp_path / "one")
    second = run_batch(plan, scenario, (3, 4), tmp_path / "two")

    assert first.batch_json_path.read_bytes() == second.batch_json_path.read_bytes()
    assert first.batch_html_path.read_bytes() == second.batch_html_path.read_bytes()
    assert (tmp_path / "one" / "seed-3" / "run.json").read_bytes() == (
        tmp_path / "two" / "seed-3" / "run.json"
    ).read_bytes()
    assert (tmp_path / "one" / "seed-3" / "report.html").read_bytes() == (
        tmp_path / "two" / "seed-3" / "report.html"
    ).read_bytes()
    artifact = build_batch_artifact(plan, scenario, first.runs, first.output_root)
    assert batch_artifact_to_json(artifact) == first.batch_json_path.read_text(encoding="utf-8")


def test_batch_continues_after_failures_and_records_reproducible_context(tmp_path: Path) -> None:
    plan = _failure_plan()
    scenario = parse_scenario_toml(_FAILURE_SCENARIO)
    root = tmp_path / "failing-batch"

    batch = run_batch(plan, scenario, (1, 2, 3), root)
    assert not batch.ok
    assert batch.completed_count == 0
    assert batch.failed_count == 3
    assert batch.requested_seeds == (1, 2, 3)

    document = json.loads(batch.batch_json_path.read_text(encoding="utf-8"))
    assert document["status"] == "failed"
    assert document["ok"] is False
    assert document["counts"] == {"requested": 3, "completed": 0, "failed": 3}
    assert document["requested_seeds"] == [1, 2, 3]
    assert [run["seed"] for run in document["runs"]] == [1, 2, 3]

    for run_record in document["runs"]:
        seed = run_record["seed"]
        seed_dir = root / f"seed-{seed}"
        assert run_record["status"] == "failed"
        assert run_record["ok"] is False
        assert run_record["failure_count"] == 1
        assert run_record["tournament_status"] == "in_progress"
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
        run_document = json.loads((seed_dir / "run.json").read_text(encoding="utf-8"))
        assert run_document["status"] == "failed"
        assert run_document["summary"]["tournament_status"] == "in_progress"
        assert len(run_document["pairing_diagnostics"]) == 1
        assert "pairing_diagnostics" in run_document
        assert run_document["divisions"][0]["rounds"][-1]["round_number"] == 4
        assert run_document["divisions"][0]["rounds"][-1]["status"] == "draft"
        assert run_document["divisions"][0]["rounds"][-1]["pairing_provenance"] is None
        assert run_document["divisions"][0]["rounds"][-1]["boards"] == []
        with SqliteTournamentRepository.open(seed_dir / "tournament.db") as repository:
            service = TournamentService(repository)
            tournament = service.get_tournament()
            audit = service.audit_history()
        assert tournament.status is TournamentStatus.IN_PROGRESS
        rounds = tournament.divisions[0].rounds
        assert [round_.status for round_ in rounds] == [
            RoundStatus.COMPLETED,
            RoundStatus.COMPLETED,
            RoundStatus.COMPLETED,
            RoundStatus.DRAFT,
        ]
        assert audit[-1].operation == "round.create"
        assert all(
            entry.operation != "round.pair" or entry.version < tournament.state_version
            for entry in audit
        )
        assert all(entry.details_dict()["proposal_id"] for entry in audit)
        # Failed pairing was not bypassed or persisted as malformed state. The
        # unfinished draft round 4 has no provenance yet; completed rounds still do.
        assert all(round_.pairing_provenance is not None for round_ in rounds[:3])
        assert rounds[3].pairing_provenance is None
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

    html_text = batch.batch_html_path.read_text(encoding="utf-8")
    assert "failed" in html_text
    assert "unsupported_round_number" in html_text
    assert 'href="seed-2/report.html"' in html_text


def test_batch_continues_after_failure_to_later_successful_seeds(tmp_path: Path) -> None:
    players = tuple(
        PlanPlayer(key, PlanPlayerDetails(key.upper(), rating=1800 - index * 100))
        for index, key in enumerate(("a", "b", "c", "d"))
    )
    plan = TournamentPlan(
        name="Mixed Seed Lab",
        planned_rounds=1,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=players,
        grouping=ExplicitGroupingConfig(
            divisions=(ExplicitDivisionConfig("open", "Open", ("a", "b", "c", "d")),)
        ),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                    strategy=SEEDED_RANDOM_STRATEGY,
                    options=SeededRandomOptions(),
                ),
            )
        ),
    )
    scenario = parse_scenario_toml(
        """
scenario_version = 1
master_seed = 1

[[scripted_results]]
division = "open"
round = 1
board = 1
score_1 = 400
score_2 = 300
players = ["a", "b"]
"""
    )
    root = tmp_path / "mixed-batch"
    batch = run_batch(plan, scenario, (1, 3), root)
    assert not batch.ok
    assert batch.completed_count == 1
    assert batch.failed_count == 1
    document = json.loads(batch.batch_json_path.read_text(encoding="utf-8"))
    assert document["status"] == "failed"
    assert document["counts"] == {"requested": 2, "completed": 1, "failed": 1}
    failed, completed = document["runs"]
    assert failed["seed"] == 1
    assert failed["status"] == "failed"
    assert failed["failure_count"] == 1
    failure = failed["failures"][0]
    assert failure["phase"] == "result"
    assert failure["operation"] == "record_game_result"
    assert failure["code"] == "scripted_target_mismatch"
    assert failure["master_seed"] == 1
    assert failure["division_key"] == "open"
    assert failure["round_number"] == 1
    assert failure["board_number"] == 1
    assert failure["context"]["expected_players"] == ["a", "b"]
    assert failure["context"]["actual_players"] == ["a", "d"]
    assert completed["seed"] == 3
    assert completed["status"] == "completed"
    assert completed["ok"] is True
    assert completed["failure_count"] == 0
    assert (root / "seed-1" / "report.html").exists()
    assert (root / "seed-3" / "report.html").exists()
    completed_doc = json.loads((root / "seed-3" / "run.json").read_text(encoding="utf-8"))
    assert completed_doc["ok"] is True


def test_batch_rejects_existing_output_and_invalid_seeds_without_writing(tmp_path: Path) -> None:
    plan = _example_plan()
    scenario = _example_scenario()

    existing_file = tmp_path / "file"
    existing_file.write_text("keep", encoding="utf-8")
    with pytest.raises(ArtifactOutputError, match="not a directory"):
        run_batch(plan, scenario, (1,), existing_file)
    assert existing_file.read_text(encoding="utf-8") == "keep"

    nonempty = tmp_path / "nonempty"
    nonempty.mkdir()
    (nonempty / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ArtifactOutputError, match="not empty"):
        run_batch(plan, scenario, (1,), nonempty)
    assert sorted(item.name for item in nonempty.iterdir()) == ["keep.txt"]

    absent = tmp_path / "absent"
    with pytest.raises(ValueError, match="at least one seed"):
        run_batch(plan, scenario, (), absent)
    assert not absent.exists()
    with pytest.raises(ValueError, match="duplicate batch seed"):
        run_batch(plan, scenario, (1, 1), absent)
    assert not absent.exists()
    with pytest.raises(ValueError, match="must be integers"):
        run_batch(plan, scenario, (True,), absent)
    assert not absent.exists()

    # A missing scripted board failure also runs to structured artifacts per seed.
    missing_board_scenario = parse_scenario_toml(
        """
scenario_version = 1
master_seed = 1

[[scripted_results]]
division = "open"
round = 1
board = 99
score_1 = 500
score_2 = 100
"""
    )
    batch = run_batch(
        _failure_plan_one_round(),
        missing_board_scenario,
        (9,),
        tmp_path / "missing-board",
    )
    assert batch.failed_count == 1
    document = json.loads(batch.batch_json_path.read_text(encoding="utf-8"))
    failure = document["runs"][0]["failures"][0]
    assert failure["phase"] == "result"
    assert failure["operation"] == "record_game_result"
    assert failure["error_type"] == "dornkirk.domain.errors.BoardNotFoundError"
    assert failure["round_number"] == 1
    assert failure["board_number"] == 99
    assert failure["seed"] is None
    assert failure["master_seed"] == 9
    assert document["runs"][0]["seed"] == 9
    assert document["runs"][0]["master_seed"] == 9


def _failure_plan_one_round() -> TournamentPlan:
    players = tuple(
        PlanPlayer(key, PlanPlayerDetails(key.upper(), rating=1800 - index * 100))
        for index, key in enumerate(("a", "b", "c", "d"))
    )
    return TournamentPlan(
        name="Missing Board Lab",
        planned_rounds=1,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=players,
        grouping=ExplicitGroupingConfig(
            divisions=(ExplicitDivisionConfig("open", "Open", ("a", "b", "c", "d")),)
        ),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                    strategy=ROUND_ROBIN_STRATEGY,
                    options=RoundRobinOptions(),
                ),
            )
        ),
    )


def test_single_run_without_batch_still_uses_fresh_output_safety(tmp_path: Path) -> None:
    plan = _example_plan()
    scenario = _example_scenario()
    artifacts = run_simulation_to_artifacts(plan, scenario, tmp_path / "single")
    assert artifacts.result.status is SimulationRunStatus.COMPLETED
    with pytest.raises(ArtifactOutputError, match="not empty"):
        run_batch(plan, scenario, (1,), tmp_path / "single")
