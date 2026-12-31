from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    BoardNotFoundError,
    ByeForfeitOutcome,
    CompletedGameLockedError,
    DivisionId,
    GameOutcome,
    InvalidValueError,
    PlayerId,
    Round,
    RoundStateError,
    RoundStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotInProgressError,
)
from tests.support import confirmed_player

TOURNAMENT_ID = TournamentId(UUID(int=1))
DIV_A = DivisionId(UUID(int=2))
P1 = PlayerId(UUID(int=11))
P2 = PlayerId(UUID(int=12))
P3 = PlayerId(UUID(int=13))
P4 = PlayerId(UUID(int=14))
P5 = PlayerId(UUID(int=15))
P6 = PlayerId(UUID(int=17))
PLAYERS = (P1, P2, P3, P4, P5, P6)
RULESET = RulesetRef("wespa", "0.1")


def _started_tournament(
    count: int = 4,
    *,
    planned_rounds: int = 6,
    bye_spread: int | None = None,
    forfeit_spread: int | None = None,
) -> Tournament:
    tournament = Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
    )
    if bye_spread is not None or forfeit_spread is not None:
        tournament = tournament.reconfigure(
            default_bye_spread=bye_spread,
            default_forfeit_spread=forfeit_spread,
        )
    tournament = tournament.add_division(DIV_A, "Open")
    for index in range(count):
        tournament = tournament.add_player(
            DIV_A,
            PLAYERS[index],
            index + 1,
            confirmed_player(f"Player {index + 1}"),
        )
    return tournament.start()


def _started_four_player_round() -> Tournament:
    tournament = _started_tournament(4).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (Board(1, (P1, P2)), Board(2, (P3, P4))),
    )
    return tournament.start_round(DIV_A, 1)


def _round(tournament: Tournament, number: int = 1) -> Round:
    return tournament.divisions[0].rounds[number - 1]


def _board(tournament: Tournament, number: int, round_number: int = 1) -> Board:
    return next(
        board for board in _round(tournament, round_number).boards if board.number == number
    )


def _completed_four_player_round() -> Tournament:
    tournament = _started_tournament(4, planned_rounds=1).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A, 1, (Board(1, (P1, P2)), Board(2, (P3, P4)))
    ).start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 350)
    return tournament.record_game_result(DIV_A, 1, 2, 350, 350)


def test_game_results_are_recorded_with_negative_scores_and_implicit_completion() -> None:
    tournament = _started_four_player_round()
    before = tournament
    assert _round(tournament).status is RoundStatus.IN_PROGRESS

    after_first = tournament.record_game_result(DIV_A, 1, 1, -50, -50)

    assert _board(after_first, 1).outcome == GameOutcome(-50, -50)
    assert _round(after_first).status is RoundStatus.IN_PROGRESS
    assert after_first.state_version == tournament.state_version + 1

    completed = after_first.record_game_result(DIV_A, 1, 2, 410, 390)

    assert _board(completed, 2).outcome == GameOutcome(410, 390)
    assert _round(completed).status is RoundStatus.COMPLETED
    assert completed.state_version == tournament.state_version + 2
    assert _round(before).boards == tournament.divisions[0].rounds[0].boards
    assert before.state_version == tournament.state_version


def test_game_result_entry_requires_started_unresolved_board_in_active_tournament() -> None:
    draft = (
        _started_tournament(4)
        .create_round(DIV_A)
        .set_draft_round(DIV_A, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    )
    with pytest.raises(RoundStateError, match="draft"):
        draft.record_game_result(DIV_A, 1, 1, 400, 300)

    tournament = _started_four_player_round().record_game_result(DIV_A, 1, 1, 400, 300)
    with pytest.raises(InvalidValueError, match="already has an outcome"):
        tournament.record_game_result(DIV_A, 1, 1, 410, 300)
    with pytest.raises(BoardNotFoundError):
        tournament.record_game_result(DIV_A, 1, 9, 400, 300)

    completed_round = tournament.record_game_result(DIV_A, 1, 2, 300, 200)
    with pytest.raises(RoundStateError, match="completed"):
        completed_round.record_game_result(DIV_A, 1, 1, 100, 100)

    single_round = _completed_four_player_round()
    completed_tournament = single_round.complete()
    with pytest.raises(TournamentNotInProgressError):
        completed_tournament.record_game_result(DIV_A, 1, 1, 100, 100)


def test_no_show_uses_defaults_and_per_outcome_overrides() -> None:
    tournament = _started_four_player_round()

    defaulted = tournament.record_no_show(DIV_A, 1, 1, P2)

    assert _board(defaulted, 1).players == (P1, P2)
    assert _board(defaulted, 1).outcome == ByeForfeitOutcome(P1, 100, -100)
    assert defaulted.state_version == tournament.state_version + 1

    overridden = defaulted.record_no_show(DIV_A, 1, 2, P4, bye_spread=40, forfeit_spread=-60)

    assert _board(overridden, 2).outcome == ByeForfeitOutcome(P3, 40, -60)
    assert _round(overridden).status is RoundStatus.COMPLETED


def test_no_show_uses_configured_tournament_defaults() -> None:
    tournament = _started_tournament(4, bye_spread=60, forfeit_spread=-80).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A, 1, (Board(1, (P1, P2)), Board(2, (P3, P4)))
    ).start_round(DIV_A, 1)

    updated = tournament.record_no_show(DIV_A, 1, 1, P1)

    assert _board(updated, 1).outcome == ByeForfeitOutcome(P2, 60, -80)


def test_no_show_rejects_absent_players_not_on_board_and_existing_outcomes() -> None:
    tournament = _started_four_player_round()

    with pytest.raises(InvalidValueError, match="absent_player_id"):
        tournament.record_no_show(DIV_A, 1, 1, P3)

    updated = tournament.record_no_show(DIV_A, 1, 1, P2)
    with pytest.raises(InvalidValueError, match="already has an outcome"):
        updated.record_no_show(DIV_A, 1, 1, P1)


def test_completed_round_accepts_game_score_correction_but_completed_tournament_does_not() -> None:
    tournament = _completed_four_player_round()
    original_pair = _board(tournament, 1).players

    corrected = tournament.correct_game_result(DIV_A, 1, 1, 390, 360)

    assert _board(corrected, 1).players == original_pair
    assert _board(corrected, 1).outcome == GameOutcome(390, 360)
    assert _round(corrected).status is RoundStatus.COMPLETED
    assert corrected.state_version == tournament.state_version + 1
    assert _board(tournament, 1).outcome == GameOutcome(400, 350)

    completed = corrected.complete()
    with pytest.raises(TournamentNotInProgressError):
        completed.correct_game_result(DIV_A, 1, 1, 420, 380)

    reopened = completed.reopen()
    assert reopened.status.value == "in_progress"
    fixed = reopened.correct_game_result(DIV_A, 1, 1, 420, 380)
    assert _board(fixed, 1).outcome == GameOutcome(420, 380)
    assert fixed.status.value == "in_progress"


def test_correct_game_result_requires_an_actual_game() -> None:
    tournament = _started_four_player_round().record_no_show(DIV_A, 1, 1, P2)

    with pytest.raises(InvalidValueError, match="does not contain a recorded game"):
        tournament.correct_game_result(DIV_A, 1, 1, 400, 300)


def test_completed_game_can_become_a_bye_forfeit_pair_and_be_restored() -> None:
    tournament = _started_tournament(4, planned_rounds=1).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4)),
        ),
    ).start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 350, 350)

    converted = tournament.replace_game_with_no_show(
        DIV_A, 1, 1, P1, bye_spread=50, forfeit_spread=-75
    )

    board = _board(converted, 1)
    assert board.players == (P1, P2)
    assert board.first_player_id == P1
    assert board.outcome == ByeForfeitOutcome(P1, 50, -75)
    assert _round(converted).status is RoundStatus.COMPLETED

    restored = converted.replace_no_show_with_game(DIV_A, 1, 1, 420, 380)

    assert _board(restored, 1).players == (P1, P2)
    assert _board(restored, 1).first_player_id == P1
    assert _board(restored, 1).outcome == GameOutcome(420, 380)
    assert _round(restored).status is RoundStatus.COMPLETED

    with pytest.raises(InvalidValueError, match="bye_player_id"):
        tournament.replace_game_with_no_show(DIV_A, 1, 1, P3)
    with pytest.raises(InvalidValueError, match="does not contain a bye/forfeit"):
        tournament.replace_no_show_with_game(DIV_A, 1, 2, 300, 200)

    completed = tournament.complete()
    with pytest.raises(TournamentNotInProgressError):
        completed.replace_game_with_no_show(DIV_A, 1, 1, P1)


def _completed_six_player_round() -> tuple[Tournament, Board]:
    tournament = _started_tournament(6).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P2), first_player_id=P2),
            Board(2, (P3, P4)),
            Board(3, (P5, P6)),
        ),
    ).start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 350)
    tournament = tournament.record_no_show(DIV_A, 1, 2, P4)
    tournament = tournament.record_no_show(DIV_A, 1, 3, P6)
    return tournament, _board(tournament, 1)


def test_repair_re_pairs_non_game_boards_and_preserves_completed_game() -> None:
    tournament, completed_board = _completed_six_player_round()
    assert _round(tournament).status is RoundStatus.COMPLETED

    repaired = tournament.repair_round(
        DIV_A,
        1,
        (
            completed_board,
            Board(2, (P3, P5)),
            Board(3, (P4, P6)),
        ),
    )

    assert _board(repaired, 1) == completed_board
    assert _board(repaired, 2).players == (P3, P5)
    assert _board(repaired, 2).outcome is None
    assert _board(repaired, 3).players == (P4, P6)
    assert _round(repaired).participants == (P1, P2, P3, P4, P5, P6)
    assert _round(repaired).status is RoundStatus.IN_PROGRESS
    assert repaired.state_version == tournament.state_version + 1

    finished = repaired.record_game_result(DIV_A, 1, 2, 360, 350)
    finished = finished.record_game_result(DIV_A, 1, 3, 350, 360)
    assert _round(finished).status is RoundStatus.COMPLETED
    assert _board(finished, 1) == completed_board


def test_repair_cannot_remove_or_change_a_completed_game_or_add_a_new_game_result() -> None:
    tournament, completed_board = _completed_six_player_round()
    before = tournament

    with pytest.raises(CompletedGameLockedError, match="Board 1"):
        tournament.repair_round(DIV_A, 1, (Board(2, (P3, P5)), Board(3, (P4, P6))))

    changed_orientation = Board(
        1,
        completed_board.players,
        first_player_id=P1,
        outcome=completed_board.outcome,
    )
    with pytest.raises(CompletedGameLockedError, match="Board 1"):
        tournament.repair_round(
            DIV_A,
            1,
            (changed_orientation, Board(2, (P3, P5)), Board(3, (P4, P6))),
        )

    with pytest.raises(InvalidValueError, match="introduce a game result"):
        tournament.repair_round(
            DIV_A,
            1,
            (
                completed_board,
                Board(2, (P3, P5), outcome=GameOutcome(300, 250)),
                Board(3, (P4, P6)),
            ),
        )

    assert tournament == before
    assert _round(tournament).status is RoundStatus.COMPLETED


def test_repair_can_leave_participants_unpaired_and_resolve_them_with_standalone_outcomes() -> None:
    tournament = _started_four_player_round()
    tournament = tournament.record_no_show(DIV_A, 1, 1, P2)
    tournament = tournament.record_no_show(DIV_A, 1, 2, P4)

    cleared = tournament.repair_round(DIV_A, 1, ())

    assert _round(cleared).boards == ()
    assert _round(cleared).standalone_outcomes == ()
    assert _round(cleared).participants == (P1, P2, P3, P4)
    assert _round(cleared).status is RoundStatus.IN_PROGRESS

    outcomes = tuple(
        StandaloneOutcome(player_id, StandaloneOutcomeKind.BYE, 100 + number)
        for number, player_id in enumerate((P1, P2, P3, P4))
    )
    resolved = cleared.repair_round(DIV_A, 1, (), outcomes)

    assert _round(resolved).standalone_outcomes == tuple(
        sorted(outcomes, key=lambda outcome: str(outcome.player_id))
    )
    assert _round(resolved).status is RoundStatus.COMPLETED


def test_makeup_replaces_non_game_outcome_after_later_round_exists_without_changing_it() -> None:
    tournament = _started_four_player_round()
    tournament = tournament.record_no_show(DIV_A, 1, 1, P2)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 400, 300)
    assert _round(tournament).status is RoundStatus.COMPLETED

    tournament = tournament.create_round(DIV_A).set_draft_round(
        DIV_A,
        2,
        (Board(1, (P1, P3)), Board(2, (P2, P4))),
    )
    tournament = tournament.start_round(DIV_A, 2)
    later_round_before = _round(tournament, 2)

    made_up = tournament.replace_no_show_with_game(DIV_A, 1, 1, 350, 360)

    assert _board(made_up, 1).players == (P1, P2)
    assert _board(made_up, 1).outcome == GameOutcome(350, 360)
    assert _round(made_up, 1).status is RoundStatus.COMPLETED
    assert _round(made_up, 2) == later_round_before
    assert made_up.state_version == tournament.state_version + 1


def test_repair_and_conversion_are_refused_after_tournament_completion() -> None:
    tournament = _completed_four_player_round().complete()

    with pytest.raises(TournamentNotInProgressError):
        tournament.repair_round(DIV_A, 1, ())
    with pytest.raises(TournamentNotInProgressError):
        tournament.replace_game_with_no_show(DIV_A, 1, 1, P1)
    with pytest.raises(TournamentNotInProgressError):
        tournament.replace_no_show_with_game(DIV_A, 1, 1, 400, 300)

    reopened = tournament.reopen()
    converted = reopened.replace_game_with_no_show(DIV_A, 1, 1, P1)
    assert _board(converted, 1).outcome == ByeForfeitOutcome(P1, 100, -100)
