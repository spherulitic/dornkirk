"""End-to-end simulation coverage for E5 strategies, as-of snapshots, and blocks."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from dornkirk.application import TournamentService
from dornkirk.domain import PairingProvenance, Round, Tournament
from dornkirk.pairing import DiagnosticCode
from dornkirk.simulation import (
    InvariantCode,
    PairingSeedSource,
    SimulationPhase,
    SimulationRunStatus,
    SimulationScenario,
    check_tournament_invariants,
    derive_pairing_seed,
    run_batch,
    run_simulation,
    run_simulation_to_artifacts,
)
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import parse_plan_toml


def _plan_toml(
    *,
    name: str,
    planned_rounds: int,
    divisions: Mapping[str, tuple[str, ...]],
    schedule: str,
) -> str:
    all_keys: list[str] = []
    for keys in divisions.values():
        all_keys.extend(keys)
    players = "\n".join(
        f'''[[players]]
key = "{key}"
name = "Player {key}"
rating = {2100 - index * 30}
'''
        for index, key in enumerate(all_keys)
    )
    division_tables = "\n".join(
        f'''[[grouping.divisions]]
key = "{division_key}"
name = "{division_key.title()}"
players = {json.dumps(list(keys))}
'''
        for division_key, keys in divisions.items()
    )
    return f'''plan_version = 1

[tournament]
name = "{name}"
planned_rounds = {planned_rounds}
ruleset = {{ identifier = "wespa", version = "0.1" }}

{players}

[grouping]
mode = "explicit"

{division_tables}

{schedule}
'''


def _players_plan(
    *,
    name: str,
    planned_rounds: int,
    count: int,
    schedule: str,
    prefix: str = "p",
) -> str:
    keys = tuple(f"{prefix}{index:02d}" for index in range(1, count + 1))
    return _plan_toml(
        name=name,
        planned_rounds=planned_rounds,
        divisions={"open": keys},
        schedule=schedule,
    )


def _snapshot(provenance: PairingProvenance | None) -> dict[str, object]:
    assert provenance is not None
    loaded = json.loads(provenance.input_snapshot)
    assert isinstance(loaded, dict)
    return loaded


def _display_pairs(tournament: Tournament) -> list[tuple[int, int]]:
    division = tournament.divisions[0]
    display = {player.id: player.display_number for player in division.players}
    round_ = division.rounds[0]
    pairs: list[tuple[int, int]] = []
    for board in round_.boards:
        first = display[board.players[0]]
        second = display[board.players[1]]
        pairs.append((min(first, second), max(first, second)))
    return sorted(pairs)


@pytest.mark.parametrize(
    ("strategy", "expected_pairs"),
    [
        ("king_of_the_hill", [(1, 2), (3, 4), (5, 6), (7, 8)]),
        ("queen_of_the_hill", [(1, 3), (2, 4), (5, 7), (6, 8)]),
    ],
)
def test_koth_qoth_simulation_uses_ranked_order_and_records_derived_seeds(
    strategy: str,
    expected_pairs: list[tuple[int, int]],
) -> None:
    plan = parse_plan_toml(
        _players_plan(
            name=f"{strategy} lab",
            planned_rounds=2,
            count=8,
            schedule=f'''[[schedule]]
division = "open"
rounds = "1-2"
strategy = "{strategy}"
strategy_version = "1"
''',
        )
    )
    result = run_simulation(plan, SimulationScenario(master_seed=55))
    assert result.ok
    assert result.status is SimulationRunStatus.COMPLETED
    assert result.failures == ()
    assert result.tournament is not None
    assert _display_pairs(result.tournament) == expected_pairs
    assert len(result.pairing_seeds) == 2
    for record in result.pairing_seeds:
        assert record.strategy_identifier == strategy
        assert record.strategy_version == "1"
        assert record.source is PairingSeedSource.DERIVED
        assert record.seed == derive_pairing_seed(
            55,
            "open",
            record.round_number,
        )
    for round_number, round_ in enumerate(result.tournament.divisions[0].rounds, start=1):
        assert round_.pairing_provenance is not None
        assert round_.pairing_provenance.seed == derive_pairing_seed(55, "open", round_number)
        snapshot = _snapshot(round_.pairing_provenance)
        assert snapshot["as_of_round"] == round_number - 1
        assert snapshot["seed"] == derive_pairing_seed(55, "open", round_number)


def test_ranking_plan_fixed_seed_is_recorded_and_master_seed_independent() -> None:
    plan = parse_plan_toml(
        _players_plan(
            name="Fixed KOTH",
            planned_rounds=1,
            count=8,
            schedule="""[[schedule]]
division = "open"
rounds = "1"
strategy = "king_of_the_hill"
options = { seed = 17 }
""",
        )
    )
    first = run_simulation(plan, SimulationScenario(master_seed=1))
    second = run_simulation(plan, SimulationScenario(master_seed=2))
    assert first.ok and second.ok
    assert first.tournament is not None and second.tournament is not None
    for result in (first, second):
        assert result.tournament is not None
        assert [record.seed for record in result.pairing_seeds] == [17]
        assert all(record.source is PairingSeedSource.PLAN for record in result.pairing_seeds)
        round_ = result.tournament.divisions[0].rounds[0]
        assert round_.pairing_provenance is not None
        assert round_.pairing_provenance.seed == 17
    first_round = first.tournament.divisions[0].rounds[0]
    second_round = second.tournament.divisions[0].rounds[0]
    assert [
        (board.number, board.players, board.first_player_id) for board in first_round.boards
    ] == [(board.number, board.players, board.first_player_id) for board in second_round.boards]
    assert first_round.standalone_outcomes == second_round.standalone_outcomes
    assert first.game_results != second.game_results


def test_swiss_repeat_cap_success_and_structured_refusal() -> None:
    failing_plan = parse_plan_toml(
        _players_plan(
            name="Swiss Cap Refusal",
            planned_rounds=2,
            count=2,
            schedule="""[[schedule]]
division = "open"
rounds = "1-2"
strategy = "swiss"
options = { allowed_repeats = 0 }
""",
        )
    )
    failed = run_simulation(failing_plan, SimulationScenario(master_seed=1))
    assert failed.status is SimulationRunStatus.FAILED
    failure = failed.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.PAIRING
    assert failure.operation == "pair_round"
    assert failure.code == DiagnosticCode.NO_LEGAL_DRAW.value
    assert failure.round_number == 2
    assert failure.division_key == "open"
    assert failed.tournament is not None
    rounds = failed.tournament.divisions[0].rounds
    assert [round_.status.value for round_ in rounds] == ["completed", "draft"]
    assert rounds[1].pairing_provenance is None
    assert failed.audit_history[-1].operation == "round.create"
    assert [entry.operation for entry in failed.audit_history].count("round.pair") == 1
    assert (
        check_tournament_invariants(
            failed.tournament,
            plan=failing_plan,
            division_keys={failed.tournament.divisions[0].id: "open"},
            require_pairing_provenance=False,
        )
        == ()
    )

    success_plan = parse_plan_toml(
        _players_plan(
            name="Swiss Cap Success",
            planned_rounds=2,
            count=2,
            schedule="""[[schedule]]
division = "open"
rounds = "1-2"
strategy = "swiss"
options = { allowed_repeats = 1 }
""",
        )
    )
    success = run_simulation(success_plan, SimulationScenario(master_seed=1))
    assert success.ok
    assert success.tournament is not None
    rounds = success.tournament.divisions[0].rounds
    assert len(rounds[0].boards) == 1
    assert set(rounds[0].boards[0].players) == set(rounds[1].boards[0].players)
    assert [record.source for record in success.pairing_seeds] == [
        PairingSeedSource.DERIVED,
        PairingSeedSource.DERIVED,
    ]


def test_regular_and_fontes_swiss_as_of_snapshots_coexist_in_one_event() -> None:
    plan = parse_plan_toml(
        _plan_toml(
            name="Regular and Fontes",
            planned_rounds=2,
            divisions={
                "open": ("o1", "o2", "o3", "o4"),
                "fontes": ("f1", "f2", "f3", "f4"),
            },
            schedule="""[[schedule]]
division = "open"
rounds = "1-2"
strategy = "swiss"
options = { allowed_repeats = 3 }

[[schedule]]
division = "fontes"
rounds = "1"
strategy = "swiss"
as_of_round = 0
options = { allowed_repeats = 3 }

[[schedule]]
division = "fontes"
rounds = "2"
strategy = "swiss"
as_of_round = 0
options = { allowed_repeats = 3 }
""",
        )
    )
    result = run_simulation(plan, SimulationScenario(master_seed=23))
    assert result.ok
    assert result.tournament is not None
    open_division, fontes_division = result.tournament.divisions
    open_rounds = open_division.rounds
    fontes_rounds = fontes_division.rounds
    assert [_snapshot(round_.pairing_provenance)["as_of_round"] for round_ in open_rounds] == [0, 1]
    assert [_snapshot(round_.pairing_provenance)["as_of_round"] for round_ in fontes_rounds] == [
        0,
        0,
    ]
    open_round_two = _snapshot(open_rounds[1].pairing_provenance)
    fontes_round_two = _snapshot(fontes_rounds[1].pairing_provenance)
    open_players = open_round_two["players"]
    fontes_players = fontes_round_two["players"]
    assert isinstance(open_players, list) and isinstance(fontes_players, list)
    assert any(
        isinstance(player, dict)
        and isinstance(player.get("history"), dict)
        and player["history"].get("games", 0) > 0
        for player in open_players
    )
    assert all(
        isinstance(player, dict)
        and isinstance(player.get("history"), dict)
        and player["history"].get("games") == 0
        and player["history"].get("points_half_units") == 0
        for player in fontes_players
    )
    assert len(result.pairing_seeds) == 4
    for record in result.pairing_seeds:
        assert record.source is PairingSeedSource.DERIVED
        assert record.seed == derive_pairing_seed(
            23,
            record.division_key,
            record.round_number,
        )


def test_quartile_three_round_block_and_fresh_block_simulate_end_to_end() -> None:
    plan = parse_plan_toml(
        _players_plan(
            name="Quartile Blocks",
            planned_rounds=6,
            count=11,
            schedule="""[[schedule]]
division = "open"
rounds = "1-3"
strategy = "quartile"
as_of_round = 0
options = { block_start_round = 1 }

[[schedule]]
division = "open"
rounds = "4-6"
strategy = "quartile"
options = { block_start_round = 4 }
""",
        )
    )
    result = run_simulation(plan, SimulationScenario(master_seed=77))
    assert result.ok
    assert result.failures == ()
    assert result.tournament is not None
    rounds = result.tournament.divisions[0].rounds
    assert len(rounds) == 6
    assert all(round_.status.value == "completed" for round_ in rounds)
    assert all(len(round_.boards) == 5 for round_ in rounds)
    assert all(len(round_.standalone_outcomes) == 1 for round_ in rounds)
    assert len(result.pairing_seeds) == 6
    block_one_seed = derive_pairing_seed(77, "open", 1)
    block_two_seed = derive_pairing_seed(77, "open", 4)
    assert block_one_seed != block_two_seed
    assert [record.seed for record in result.pairing_seeds[:3]] == [block_one_seed] * 3
    assert [record.seed for record in result.pairing_seeds[3:]] == [block_two_seed] * 3
    assert all(record.source is PairingSeedSource.DERIVED for record in result.pairing_seeds)
    assert all(record.strategy_identifier == "quartile" for record in result.pairing_seeds)

    snapshots = [_snapshot(round_.pairing_provenance) for round_ in rounds]
    assert [snapshot["as_of_round"] for snapshot in snapshots] == [0, 0, 0, 3, 3, 3]
    assert [snapshot["options"] for snapshot in snapshots] == [
        {"block_start_round": 1, "kind": "quartile"},
        {"block_start_round": 1, "kind": "quartile"},
        {"block_start_round": 1, "kind": "quartile"},
        {"block_start_round": 4, "kind": "quartile"},
        {"block_start_round": 4, "kind": "quartile"},
        {"block_start_round": 4, "kind": "quartile"},
    ]
    assert [snapshot["seed"] for snapshot in snapshots] == [
        block_one_seed,
        block_one_seed,
        block_one_seed,
        block_two_seed,
        block_two_seed,
        block_two_seed,
    ]
    assert snapshots[0]["players"] == snapshots[1]["players"] == snapshots[2]["players"]
    assert snapshots[3]["players"] == snapshots[4]["players"] == snapshots[5]["players"]


def test_strategy_switch_after_quartile_block_simulates() -> None:
    plan = parse_plan_toml(
        _players_plan(
            name="Quartile then Swiss",
            planned_rounds=4,
            count=8,
            schedule="""[[schedule]]
division = "open"
rounds = "1-3"
strategy = "quartile"
as_of_round = 0
options = { block_start_round = 1, seed = 123 }

[[schedule]]
division = "open"
rounds = "4"
strategy = "swiss"
options = { allowed_repeats = 1 }
""",
        )
    )
    result = run_simulation(plan, SimulationScenario(master_seed=9))
    assert result.ok
    assert result.tournament is not None
    rounds = result.tournament.divisions[0].rounds
    strategies: list[str] = []
    for round_ in rounds:
        assert round_.pairing_provenance is not None
        strategies.append(round_.pairing_provenance.strategy_identifier)
    assert strategies == ["quartile", "quartile", "quartile", "swiss"]
    assert [record.source for record in result.pairing_seeds] == [
        PairingSeedSource.PLAN,
        PairingSeedSource.PLAN,
        PairingSeedSource.PLAN,
        PairingSeedSource.DERIVED,
    ]
    assert [record.seed for record in result.pairing_seeds[:3]] == [123, 123, 123]


def test_quartile_simulation_failure_writes_structured_artifacts_without_partial_write(
    tmp_path: Path,
) -> None:
    plan = parse_plan_toml(
        _players_plan(
            name="Too Small Quartile",
            planned_rounds=1,
            count=4,
            schedule="""[[schedule]]
division = "open"
rounds = "1"
strategy = "quartile"
""",
        )
    )
    output = tmp_path / "quartile-failure"
    artifacts = run_simulation_to_artifacts(plan, SimulationScenario(master_seed=4), output)
    result = artifacts.result
    assert result.status is SimulationRunStatus.FAILED
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.PAIRING
    assert failure.operation == "pair_round"
    assert failure.code == DiagnosticCode.NO_LEGAL_DRAW.value
    assert failure.diagnostics[0].context["reason"] == "below_minimum_field_size"
    assert failure.diagnostics[0].context["minimum_eligible_player_count"] == 8
    document = json.loads(artifacts.run_json_path.read_text(encoding="utf-8"))
    assert document["ok"] is False
    assert document["failures"][0]["code"] == "no_legal_draw"
    assert document["pairing_diagnostics"][0]["context"]["reason"] == "below_minimum_field_size"
    assert (output / "report.html").exists()
    assert artifacts.database_path is not None
    with SqliteTournamentRepository.open(artifacts.database_path) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        audit = service.audit_history()
    assert tournament is not None
    assert tournament.status.value == "in_progress"
    round_ = tournament.divisions[0].rounds[0]
    assert round_.status.value == "draft"
    assert round_.pairing_provenance is None
    assert round_.boards == ()
    assert audit[-1].operation == "round.create"
    assert result.invariant_violations == ()


@pytest.mark.parametrize(
    ("schedule", "reason"),
    [
        (
            """[[schedule]]
division = "open"
rounds = "1"
strategy = "quartile"

[[schedule]]
division = "open"
rounds = "2"
strategy = "quartile"
""",
            "unfinished_block_restart",
        ),
        (
            """[[schedule]]
division = "open"
rounds = "1"
strategy = "quartile"
options = { seed = 42 }

[[schedule]]
division = "open"
rounds = "2"
strategy = "quartile"
options = { block_start_round = 1, seed = 43 }
""",
            "seed_mismatch",
        ),
    ],
)
def test_quartile_continuation_plan_mistakes_fail_structured(
    schedule: str,
    reason: str,
) -> None:
    plan = parse_plan_toml(
        _players_plan(
            name="Quartile Continuation Refusal",
            planned_rounds=2,
            count=10,
            schedule=schedule,
        )
    )
    result = run_simulation(plan, SimulationScenario(master_seed=6))
    assert result.status is SimulationRunStatus.FAILED
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.PAIRING
    assert failure.operation == "pair_round"
    assert failure.code == DiagnosticCode.QUARTILE_BLOCK_CONTINUITY.value
    assert failure.round_number == 2
    assert any(item.context.get("reason") == reason for item in failure.diagnostics)
    assert result.tournament is not None
    rounds = result.tournament.divisions[0].rounds
    assert [round_.status.value for round_ in rounds] == ["completed", "draft"]
    assert rounds[0].pairing_provenance is not None
    assert rounds[1].pairing_provenance is None
    assert result.audit_history[-1].operation == "round.create"


def test_mixed_e5_plan_artifacts_and_batch_are_deterministic(tmp_path: Path) -> None:
    plan = parse_plan_toml(
        _plan_toml(
            name="E5 Mixed Lab",
            planned_rounds=3,
            divisions={
                "open": tuple(f"o{index}" for index in range(1, 9)),
                "inter": tuple(f"i{index}" for index in range(1, 9)),
            },
            schedule="""[[schedule]]
division = "open"
rounds = "1"
strategy = "king_of_the_hill"
as_of_round = 0
options = { seed = 11 }

[[schedule]]
division = "open"
rounds = "2"
strategy = "swiss"
as_of_round = 1
options = { allowed_repeats = 2 }

[[schedule]]
division = "open"
rounds = "3"
strategy = "swiss"
as_of_round = 1
options = { allowed_repeats = 2 }

[[schedule]]
division = "inter"
rounds = "1-3"
strategy = "quartile"
as_of_round = 0
options = { block_start_round = 1, seed = 5 }
""",
        )
    )
    scenario = SimulationScenario(master_seed=31)
    first = run_simulation_to_artifacts(plan, scenario, tmp_path / "first")
    second = run_simulation_to_artifacts(plan, scenario, tmp_path / "second")
    assert first.result.ok and second.result.ok
    assert first.run_json_path.read_bytes() == second.run_json_path.read_bytes()
    assert first.report_html_path.read_bytes() == second.report_html_path.read_bytes()
    assert first.result.tournament == second.result.tournament
    assert first.result.audit_history == second.result.audit_history
    assert first.result.pairing_seeds == second.result.pairing_seeds
    assert first.result.standings == second.result.standings
    assert first.database_path is not None and second.database_path is not None
    with (
        SqliteTournamentRepository.open(first.database_path) as repo_one,
        SqliteTournamentRepository.open(second.database_path) as repo_two,
    ):
        assert repo_one.get() == repo_two.get()
        assert repo_one.audit_history() == repo_two.audit_history()

    document = json.loads(first.run_json_path.read_text(encoding="utf-8"))
    assert document["ok"] is True
    pairing_seeds = document["seeds"]["pairing"]
    assert [item["strategy_identifier"] for item in pairing_seeds] == [
        "king_of_the_hill",
        "quartile",
        "swiss",
        "quartile",
        "swiss",
        "quartile",
    ]
    assert pairing_seeds[0]["source"] == "plan"
    assert pairing_seeds[0]["seed"] == 11
    quartile_seeds = [item for item in pairing_seeds if item["strategy_identifier"] == "quartile"]
    assert [item["seed"] for item in quartile_seeds] == [5, 5, 5]
    assert all(item["source"] == "plan" for item in quartile_seeds)
    swiss_seeds = [item for item in pairing_seeds if item["strategy_identifier"] == "swiss"]
    assert all(item["source"] == "derived" for item in swiss_seeds)
    assert [item["seed"] for item in swiss_seeds] == [
        derive_pairing_seed(31, "open", 2),
        derive_pairing_seed(31, "open", 3),
    ]
    open_resolved = next(
        item for item in document["plan"]["resolved"]["schedule"] if item["division_key"] == "open"
    )
    assert [round_["as_of_round"] for round_ in open_resolved["rounds"]] == [0, 1, 1]
    inter_resolved = next(
        item for item in document["plan"]["resolved"]["schedule"] if item["division_key"] == "inter"
    )
    assert all(round_["as_of_round"] == 0 for round_ in inter_resolved["rounds"])
    schedule_by_division = {item["division_id"]: item for item in document["schedule"]}
    assert len(schedule_by_division) == 2
    assert any(
        round_["as_of_round"] == 1 for item in document["schedule"] for round_ in item["rounds"]
    )

    batch = run_batch(plan, scenario, (1, 2), tmp_path / "batch-one")
    batch_repeat = run_batch(plan, scenario, (1, 2), tmp_path / "batch-two")
    assert batch.ok and batch_repeat.ok
    assert batch.batch_json_path.read_bytes() == batch_repeat.batch_json_path.read_bytes()
    assert batch.batch_html_path.read_bytes() == batch_repeat.batch_html_path.read_bytes()
    seed_one = json.loads((batch.output_root / "seed-1" / "run.json").read_text(encoding="utf-8"))
    seed_two = json.loads((batch.output_root / "seed-2" / "run.json").read_text(encoding="utf-8"))
    assert seed_one["ok"] is True and seed_two["ok"] is True
    assert seed_one["seeds"]["pairing"] != seed_two["seeds"]["pairing"]
    for seed_document in (seed_one, seed_two):
        quartile_seed_values = [
            item["seed"]
            for item in seed_document["seeds"]["pairing"]
            if item["strategy_identifier"] == "quartile"
        ]
        assert quartile_seed_values == [5, 5, 5]


def test_invariants_detect_as_of_provenance_mismatch_with_plan_policy() -> None:
    plan = parse_plan_toml(
        _players_plan(
            name="As-Of Invariant",
            planned_rounds=1,
            count=2,
            schedule="""[[schedule]]
division = "open"
rounds = "1"
strategy = "swiss"
as_of_round = 0
options = { allowed_repeats = 1 }
""",
        )
    )
    result = run_simulation(plan, SimulationScenario(master_seed=2))
    assert result.ok and result.tournament is not None
    tournament = result.tournament
    division = tournament.divisions[0]
    round_ = division.rounds[0]
    provenance = round_.pairing_provenance
    assert provenance is not None
    payload = _snapshot(provenance)
    payload["as_of_round"] = 1
    tampered_provenance = replace(
        provenance,
        input_snapshot=json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ),
    )
    tampered_round: Round = replace(round_, pairing_provenance=tampered_provenance)
    tampered_division = replace(division, rounds=(tampered_round,))
    tampered_tournament = replace(tournament, divisions=(tampered_division,))
    violations = check_tournament_invariants(
        tampered_tournament,
        plan=plan,
        division_keys={division.id: "open"},
        require_pairing_provenance=True,
    )
    mismatch = next(
        violation
        for violation in violations
        if violation.code is InvariantCode.PAIRING_PROVENANCE_MISMATCH
        and violation.context.get("reason") == "plan_as_of_round"
    )
    assert mismatch.round_number == 1
    assert mismatch.context["expected_as_of_round"] == 0
    assert mismatch.context["actual_as_of_round"] == 1
