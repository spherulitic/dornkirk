import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from dornkirk.application import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    Actor,
    AuditEntry,
    ChangeSource,
    DiagnosticCode,
    ManualBoard,
    ManualOptions,
    PairingError,
    RequestContext,
    RoundRobinOptions,
    SeededRandomOptions,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    Division,
    DivisionId,
    Player,
    PlayerId,
    Round,
    RoundStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentStatus,
)
from dornkirk.rules import DivisionStandings, StandingsRow, calculate_standings
from dornkirk.storage import SqliteTournamentRepository
from tests.support import confirmed_player

NOW = datetime(2026, 3, 14, 9, 0, tzinfo=UTC)
HUMAN = RequestContext(Actor("local-director", "Local Tournament Director"), ChangeSource.HUMAN)
WESPA_0_1 = RulesetRef("wespa", "0.1")


class FixedClock:
    def now(self) -> datetime:
        return NOW


class SequentialIdGenerator:
    def __init__(self) -> None:
        self._tournament_value = 1000
        self._division_value = 2000
        self._player_value = 3000

    def new_tournament_id(self) -> TournamentId:
        self._tournament_value += 1
        return TournamentId(UUID(int=self._tournament_value))

    def new_division_id(self) -> DivisionId:
        self._division_value += 1
        return DivisionId(UUID(int=self._division_value))

    def new_player_id(self) -> PlayerId:
        self._player_value += 1
        return PlayerId(UUID(int=self._player_value))


def _service(repository: SqliteTournamentRepository) -> TournamentService:
    return TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )


def _division_named(tournament: Tournament, name: str) -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"Division {name!r} was not found in test tournament.")


def _player_named(tournament: Tournament, name: str) -> Player:
    for division in tournament.divisions:
        for player in division.players:
            if player.details.name == name:
                return player
    raise AssertionError(f"Player {name!r} was not found in test tournament.")


def _round(tournament: Tournament, division_id: DivisionId, number: int) -> Round:
    division = next(division for division in tournament.divisions if division.id == division_id)
    return next(round_ for round_ in division.rounds if round_.number == number)


def _standing_row(standings: DivisionStandings, player_id: PlayerId) -> StandingsRow:
    return next(row for row in standings.rows if row.player_id == player_id)


def _assert_unchanged(
    service: TournamentService,
    tournament: Tournament,
    history: tuple[AuditEntry, ...],
) -> None:
    assert service.get_tournament() == tournament
    assert service.audit_history() == history


def _play_round(
    service: TournamentService,
    division_id: DivisionId,
    round_number: int,
    *,
    scores: tuple[tuple[int, int], ...] = ((410, 350), (390, 360)),
) -> Tournament:
    service.start_round(division_id, round_number, context=HUMAN)
    round_ = service.get_round(division_id, round_number)
    for board, (score_1, score_2) in zip(round_.boards, scores, strict=True):
        service.record_game_result(
            division_id,
            round_number,
            board.number,
            score_1,
            score_2,
            context=HUMAN,
        )
    return service.get_tournament()


def test_e3_pairing_headless_workflow_survives_copy_and_reopen(tmp_path: Path) -> None:
    source_path = tmp_path / "spring-e3.db"

    with SqliteTournamentRepository.create_file(source_path) as repository:
        service = _service(repository)

        tournament = service.create_tournament(
            name="Dornkirk Spring E3 Open",
            ruleset=WESPA_0_1,
            planned_rounds=4,
            context=HUMAN,
        )
        tournament = service.add_division("Open", context=HUMAN)
        division_id = _division_named(tournament, "Open").id
        for name in ("Alice", "Bob", "Cara", "Dan", "Eve"):
            tournament = service.add_player(
                division_id,
                confirmed_player(f"{name} Example"),
                context=HUMAN,
            )
        service.reconfigure_tournament(default_bye_spread=60, context=HUMAN)
        started = service.start_tournament(context=HUMAN)
        assert started.status is TournamentStatus.IN_PROGRESS
        assert started.default_bye_spread == 60

        alice = _player_named(started, "Alice Example").id
        bob = _player_named(started, "Bob Example").id
        cara = _player_named(started, "Cara Example").id
        dan = _player_named(started, "Dan Example").id
        eve = _player_named(started, "Eve Example").id

        # Round 1: manual explicit boards/order/orientation, explicit bye.
        service.create_round(division_id, context=HUMAN)
        paired_round_one = service.pair_round(
            division_id,
            1,
            strategy=MANUAL_STRATEGY,
            options=ManualOptions(
                boards=(
                    ManualBoard((alice, bob), alice),
                    ManualBoard((cara, dan), dan),
                ),
                byes=(eve,),
            ),
            context=HUMAN,
        )
        round_one = _round(paired_round_one, division_id, 1)
        assert round_one.boards == (
            Board(1, (alice, bob), first_player_id=alice),
            Board(2, (cara, dan), first_player_id=dan),
        )
        assert round_one.standalone_outcomes == (
            StandaloneOutcome(eve, StandaloneOutcomeKind.BYE, 60),
        )
        provenance_one = round_one.pairing_provenance
        assert provenance_one is not None
        assert provenance_one.strategy_identifier == "manual"
        assert provenance_one.strategy_version == "1"
        assert provenance_one.ruleset == WESPA_0_1
        assert provenance_one.seed is None

        _play_round(service, division_id, 1, scores=((410, 350), (380, 390)))
        standings_after_one = service.get_division_standings(division_id)
        assert _standing_row(standings_after_one, alice).points == Decimal("1")
        assert _standing_row(standings_after_one, alice).spread == 60
        assert _standing_row(standings_after_one, dan).points == Decimal("1")
        assert _standing_row(standings_after_one, eve).points == Decimal("1")
        assert _standing_row(standings_after_one, eve).byes == 1

        # Round 2: seeded random with an explicit seed and odd-field bye.
        service.create_round(division_id, context=HUMAN)
        paired_round_two = service.pair_round(
            division_id,
            2,
            strategy=SEEDED_RANDOM_STRATEGY,
            options=SeededRandomOptions(),
            seed=2026,
            context=HUMAN,
        )
        round_two = _round(paired_round_two, division_id, 2)
        assert round_two.boards == (
            Board(1, (eve, cara), first_player_id=cara),
            Board(2, (bob, dan), first_player_id=bob),
        )
        assert round_two.standalone_outcomes == (
            StandaloneOutcome(alice, StandaloneOutcomeKind.BYE, 60),
        )
        provenance_two = round_two.pairing_provenance
        assert provenance_two is not None
        assert provenance_two.strategy_identifier == "seeded_random"
        assert provenance_two.strategy_version == "1"
        assert provenance_two.seed == 2026
        payload = json.loads(provenance_two.input_snapshot)
        assert payload["round_number"] == 2
        assert payload["seed"] == 2026
        assert payload["ruleset"] == {"identifier": "wespa", "version": "0.1"}
        history_by_number = {
            player["display_number"]: player["history"] for player in payload["players"]
        }
        assert history_by_number[1]["points_half_units"] == 2
        assert history_by_number[1]["previous_opponents"] == [str(bob)]
        assert history_by_number[4]["previous_opponents"] == [str(cara)]

        _play_round(service, division_id, 2, scores=((400, 360), (350, 370)))
        standings_after_two = service.get_division_standings(division_id)
        assert [row.player_name for row in standings_after_two.rows] == [
            "Alice Example",
            "Eve Example",
            "Dan Example",
            "Cara Example",
            "Bob Example",
        ]
        assert _standing_row(standings_after_two, alice).points == Decimal("2")
        assert _standing_row(standings_after_two, alice).spread == 120
        assert _standing_row(standings_after_two, eve).points == Decimal("2")
        assert _standing_row(standings_after_two, dan).points == Decimal("2")

        # Round 3: round-robin with an odd-field bye.
        service.create_round(division_id, context=HUMAN)
        paired_round_three = service.pair_round(
            division_id,
            3,
            strategy=ROUND_ROBIN_STRATEGY,
            options=RoundRobinOptions(),
            context=HUMAN,
        )
        round_three = _round(paired_round_three, division_id, 3)
        assert len(round_three.boards) == 2
        assert len(round_three.standalone_outcomes) == 1
        bye_three = round_three.standalone_outcomes[0]
        assert bye_three.kind is StandaloneOutcomeKind.BYE
        assert bye_three.spread == 60
        assert round_three.entry_player_ids == {alice, bob, cara, dan, eve}
        provenance_three = round_three.pairing_provenance
        assert provenance_three is not None
        assert provenance_three.strategy_identifier == "round_robin"
        assert provenance_three.strategy_version == "1"
        assert provenance_three.seed is None

        _play_round(service, division_id, 3, scores=((410, 350), (390, 360)))
        standings_after_three = service.get_division_standings(division_id)
        round_three_bye_player = _standing_row(standings_after_three, bye_three.player_id)
        assert round_three_bye_player.byes >= 1
        assert any(row.points > Decimal("2") for row in standings_after_three.rows)

        # Round 4: replace, failed pairing atomicity, replacement, manual edit clearing.
        service.create_round(division_id, context=HUMAN)
        paired_round_four = service.pair_round(
            division_id,
            4,
            strategy=SEEDED_RANDOM_STRATEGY,
            options=SeededRandomOptions(),
            seed=99,
            context=HUMAN,
        )
        round_four_before_failure = _round(paired_round_four, division_id, 4)
        assert round_four_before_failure.pairing_provenance is not None
        assert round_four_before_failure.pairing_provenance.seed == 99
        failed_snapshot = service.get_tournament()
        failed_history = service.audit_history()

        with pytest.raises(PairingError) as failed:
            service.pair_round(
                division_id,
                4,
                strategy=SEEDED_RANDOM_STRATEGY,
                options=SeededRandomOptions(),
                context=HUMAN,
            )
        assert failed.value.diagnostics[0].code is DiagnosticCode.SEED_REQUIRED
        assert failed.value.diagnostics[0].context == {
            "strategy": "seeded_random",
            "version": "1",
        }
        _assert_unchanged(service, failed_snapshot, failed_history)
        assert _round(service.get_tournament(), division_id, 4) == round_four_before_failure

        replaced = service.pair_round(
            division_id,
            4,
            strategy=ROUND_ROBIN_STRATEGY,
            options=RoundRobinOptions(),
            context=HUMAN,
        )
        replaced_round = _round(replaced, division_id, 4)
        assert replaced_round.pairing_provenance is not None
        assert replaced_round.pairing_provenance.strategy_identifier == "round_robin"
        assert replaced_round.pairing_provenance.seed is None
        assert replaced_round != round_four_before_failure

        board_one = replaced_round.boards[0]
        edited = service.set_draft_board_first_player(
            division_id,
            4,
            1,
            board_one.players[1],
            context=HUMAN,
        )
        assert _round(edited, division_id, 4).pairing_provenance is None

        manual_final = service.pair_round(
            division_id,
            4,
            strategy=MANUAL_STRATEGY,
            options=ManualOptions(
                boards=(
                    ManualBoard((alice, eve), alice),
                    ManualBoard((bob, cara), bob),
                ),
                byes=(dan,),
            ),
            context=HUMAN,
        )
        final_round_four = _round(manual_final, division_id, 4)
        assert final_round_four.pairing_provenance is not None
        assert final_round_four.pairing_provenance.strategy_identifier == "manual"
        assert final_round_four.standalone_outcomes == (
            StandaloneOutcome(dan, StandaloneOutcomeKind.BYE, 60),
        )
        _play_round(service, division_id, 4, scores=((420, 340), (380, 360)))
        completed = service.complete_tournament(context=HUMAN)
        assert completed.status is TournamentStatus.COMPLETED

        final_tournament = service.get_tournament()
        final_history = service.audit_history()
        final_standings = service.get_division_standings(division_id)
        assert final_standings == calculate_standings(final_tournament, division_id)
        assert len(final_history) == final_tournament.state_version
        assert [entry.version for entry in final_history] == list(
            range(1, final_tournament.state_version + 1)
        )
        assert final_history[-1].operation == "tournament.complete"
        pair_entries = [entry for entry in final_history if entry.operation == "round.pair"]
        assert len(pair_entries) == 6
        assert [entry.details_dict()["strategy_identifier"] for entry in pair_entries] == [
            "manual",
            "seeded_random",
            "round_robin",
            "seeded_random",
            "round_robin",
            "manual",
        ]
        assert pair_entries[1].details_dict()["seed"] == 2026
        assert pair_entries[3].details_dict()["seed"] == 99
        assert pair_entries[2].details_dict()["seed"] is None
        assert all(
            isinstance(entry.details_dict()["input_snapshot_sha256"], str) for entry in pair_entries
        )
        assert all("input_snapshot" not in entry.details_dict() for entry in pair_entries)

        # Final provenance snapshot before closing the database.
        expected_provenance = {
            round_.number: round_.pairing_provenance for round_ in completed.divisions[0].rounds
        }
        assert expected_provenance[1] is not None
        assert expected_provenance[1].strategy_identifier == "manual"
        assert expected_provenance[2] is not None
        assert expected_provenance[2].strategy_identifier == "seeded_random"
        assert expected_provenance[2].seed == 2026
        assert expected_provenance[3] is not None
        assert expected_provenance[3].strategy_identifier == "round_robin"
        assert expected_provenance[4] is not None
        assert expected_provenance[4].strategy_identifier == "manual"
        assert all(
            round_.status is RoundStatus.COMPLETED for round_ in completed.divisions[0].rounds
        )

    copy_path = tmp_path / "copied-spring-e3.db"
    shutil.copyfile(source_path, copy_path)
    assert copy_path.read_bytes() == source_path.read_bytes()
    assert sorted(item.name for item in tmp_path.iterdir()) == [
        copy_path.name,
        source_path.name,
    ]

    with SqliteTournamentRepository.open(copy_path) as reopened_repository:
        reopened_service = _service(reopened_repository)
        reopened_tournament = reopened_service.get_tournament()
        reopened_history = reopened_service.audit_history()
        reopened_standings = reopened_service.get_division_standings(division_id)
        reopened_provenance = {
            round_.number: round_.pairing_provenance
            for round_ in _division_named(reopened_tournament, "Open").rounds
        }

    assert reopened_tournament == final_tournament
    assert reopened_history == final_history
    assert reopened_standings == final_standings
    assert reopened_standings.rows == final_standings.rows
    assert reopened_provenance == expected_provenance


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[2]


def test_pairing_example_runs_and_persists_paired_rounds(tmp_path: Path) -> None:
    script = _repository_root() / "examples" / "pairing.py"
    database_path = tmp_path / "pairing-example.db"

    result = subprocess.run(
        [sys.executable, str(script), str(database_path)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Round 1: manual" in result.stdout
    assert "Round 2: seeded_random, seed 2026" in result.stdout
    assert "Round 3: round_robin" in result.stdout
    assert "Bye: Eve Example (spread +75)" in result.stdout
    assert "Completed 'Dornkirk Pairing Night'" in result.stdout

    with SqliteTournamentRepository.open(database_path) as repository:
        service = _service(repository)
        tournament = service.get_tournament()
        history = service.audit_history()
        division = _division_named(tournament, "Open")
        standings = service.get_division_standings(division.id)

    assert tournament.status is TournamentStatus.COMPLETED
    assert tournament.ruleset == RulesetRef("wespa", "0.1")
    assert tournament.default_bye_spread == 75
    assert [round_.number for round_ in division.rounds] == [1, 2, 3]
    assert all(round_.status is RoundStatus.COMPLETED for round_ in division.rounds)
    provenances = [round_.pairing_provenance for round_ in division.rounds]
    assert all(provenance is not None for provenance in provenances)
    assert [provenance.strategy_identifier for provenance in provenances if provenance] == [
        "manual",
        "seeded_random",
        "round_robin",
    ]
    seeded_provenance = division.rounds[1].pairing_provenance
    assert seeded_provenance is not None
    assert seeded_provenance.seed == 2026
    assert all(len(round_.standalone_outcomes) == 1 for round_ in division.rounds)
    assert all(round_.standalone_outcomes[0].spread == 75 for round_ in division.rounds)
    assert len(standings.rows) == 5
    assert len(history) == tournament.state_version
    assert [entry.operation for entry in history].count("round.pair") == 3
    assert sorted(item.name for item in tmp_path.iterdir()) == [database_path.name]


def test_pairing_example_rejects_existing_file_and_bad_usage(tmp_path: Path) -> None:
    script = _repository_root() / "examples" / "pairing.py"
    existing = tmp_path / "existing.db"
    existing.write_bytes(b"keep")

    usage = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert usage.returncode == 2
    assert "Usage:" in usage.stderr

    refused = subprocess.run(
        [sys.executable, str(script), str(existing)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode == 1
    assert "Could not create example tournament" in refused.stderr
    assert existing.read_bytes() == b"keep"
