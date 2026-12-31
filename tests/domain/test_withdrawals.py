from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    DivisionId,
    GameOutcome,
    Player,
    PlayerId,
    PlayerStatus,
    PlayerStatusError,
    Round,
    RoundNotReadyError,
    RoundStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
)
from tests.support import confirmed_player

TOURNAMENT_ID = TournamentId(UUID(int=1))
DIV_A = DivisionId(UUID(int=2))
P1 = PlayerId(UUID(int=11))
P2 = PlayerId(UUID(int=12))
P3 = PlayerId(UUID(int=13))
P4 = PlayerId(UUID(int=14))
P5 = PlayerId(UUID(int=15))
PLAYERS = (P1, P2, P3, P4, P5)
RULESET = RulesetRef("wespa", "0.1")


def _started_tournament(count: int = 4) -> Tournament:
    tournament = Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=6,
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


def _round(tournament: Tournament, number: int) -> Round:
    return tournament.divisions[0].rounds[number - 1]


def _board(tournament: Tournament, round_number: int, board_number: int) -> Board:
    return next(
        board for board in _round(tournament, round_number).boards if board.number == board_number
    )


def _player(tournament: Tournament, player_id: PlayerId) -> Player:
    return next(player for player in tournament.divisions[0].players if player.id == player_id)


def _create_started_round(
    tournament: Tournament, number: int, boards: tuple[Board, ...]
) -> Tournament:
    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, number, boards)
    return tournament.start_round(DIV_A, number)


def test_withdrawal_updates_completed_in_progress_and_draft_rounds_differently() -> None:
    tournament = _started_tournament(4)
    tournament = _create_started_round(tournament, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 350)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 360, 340)
    first_before = _round(tournament, 1)
    assert first_before.status is RoundStatus.COMPLETED

    tournament = _create_started_round(tournament, 2, (Board(1, (P1, P3)), Board(2, (P2, P4))))
    tournament = tournament.create_round(DIV_A).set_draft_round(
        DIV_A, 3, (Board(1, (P1, P4)), Board(2, (P2, P3)))
    )

    withdrawn = tournament.withdraw_player(P1)

    assert withdrawn.state_version == tournament.state_version + 1
    assert _player(withdrawn, P1).status is PlayerStatus.WITHDRAWN
    assert _round(withdrawn, 1) == first_before

    second = _round(withdrawn, 2)
    assert [board.players for board in second.boards] == [(P2, P4)]
    assert second.boards[0].outcome is None
    assert second.standalone_outcomes == (StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 100),)
    assert second.participants == (P2, P3, P4)
    assert second.status is RoundStatus.IN_PROGRESS

    third = _round(withdrawn, 3)
    assert [board.players for board in third.boards] == [(P2, P3)]
    assert third.standalone_outcomes == (StandaloneOutcome(P4, StandaloneOutcomeKind.BYE, 100),)
    assert third.status is RoundStatus.DRAFT

    with pytest.raises(PlayerStatusError):
        withdrawn.withdraw_player(P1)
    assert withdrawn.state_version == tournament.state_version + 1


def test_draft_withdrawal_can_remove_pending_standalone_bye() -> None:
    tournament = _started_tournament(5).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (Board(1, (P1, P2)), Board(2, (P3, P4))),
        (StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),),
    )

    first = tournament.withdraw_player(P1)

    round_ = _round(first, 1)
    assert [board.players for board in round_.boards] == [(P3, P4)]
    assert round_.standalone_outcomes == (
        StandaloneOutcome(P2, StandaloneOutcomeKind.BYE, 100),
        StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),
    )

    second = first.withdraw_player(P5)

    assert _round(second, 1).standalone_outcomes == (
        StandaloneOutcome(P2, StandaloneOutcomeKind.BYE, 100),
    )
    assert _player(second, P5).status is PlayerStatus.WITHDRAWN


def test_withdrawal_removes_pending_bye_but_keeps_recorded_game_in_in_progress_round() -> None:
    tournament = _started_tournament(5).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (Board(1, (P1, P2)), Board(2, (P3, P4))),
        (StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),),
    )
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)

    without_pending_bye = tournament.withdraw_player(P5)
    round_after_p5 = _round(without_pending_bye, 1)
    assert round_after_p5.standalone_outcomes == ()
    assert round_after_p5.participants == (P1, P2, P3, P4)
    assert round_after_p5.status is RoundStatus.IN_PROGRESS
    assert _board(without_pending_bye, 1, 1).outcome == GameOutcome(400, 300)

    round_before_p1 = _round(without_pending_bye, 1)
    after_p1 = without_pending_bye.withdraw_player(P1)

    assert _round(after_p1, 1) == round_before_p1
    assert _player(after_p1, P1).status is PlayerStatus.WITHDRAWN


def test_completed_round_is_untouched_by_withdrawal_even_with_standalone_bye() -> None:
    tournament = _started_tournament(5).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (Board(1, (P1, P2)), Board(2, (P3, P4))),
        (StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),),
    )
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 350, 350)
    assert _round(tournament, 1).status is RoundStatus.COMPLETED
    completed_round = _round(tournament, 1)

    withdrawn = tournament.withdraw_player(P5)

    assert _round(withdrawn, 1) == completed_round
    assert _player(withdrawn, P5).status is PlayerStatus.WITHDRAWN


def test_withdrawal_can_leave_opponent_unpaired_for_manual_repair() -> None:
    tournament = _started_tournament(4)
    tournament = _create_started_round(tournament, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))

    withdrawn = tournament.withdraw_player(P1, opponents_get_bye=False)

    round_ = _round(withdrawn, 1)
    assert [board.players for board in round_.boards] == [(P3, P4)]
    assert round_.standalone_outcomes == ()
    assert round_.participants == (P2, P3, P4)
    assert round_.status is RoundStatus.IN_PROGRESS

    repaired = withdrawn.repair_round(
        DIV_A,
        1,
        (Board(2, (P3, P4)),),
        (StandaloneOutcome(P2, StandaloneOutcomeKind.BYE, 100),),
    )
    assert _round(repaired, 1).status is RoundStatus.IN_PROGRESS
    finished = repaired.record_game_result(DIV_A, 1, 2, 400, 300)
    assert _round(finished, 1).status is RoundStatus.COMPLETED


def test_draft_withdrawal_without_opponent_bye_leaves_opponent_out_of_draft() -> None:
    tournament = _started_tournament(4).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (Board(1, (P1, P2)), Board(2, (P3, P4))),
    )

    withdrawn = tournament.withdraw_player(P1, opponents_get_bye=False)

    round_ = _round(withdrawn, 1)
    assert round_.boards == (Board(2, (P3, P4)),)
    assert round_.standalone_outcomes == ()
    assert round_.status is RoundStatus.DRAFT
    with pytest.raises(RoundNotReadyError):
        withdrawn.start_round(DIV_A, 1)


def test_reentry_does_not_change_completed_rounds_but_allows_new_pairing() -> None:
    tournament = _started_tournament(4)
    tournament = _create_started_round(tournament, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 350, 350)
    first_before = _round(tournament, 1)

    withdrawn = tournament.withdraw_player(P2)
    draft = withdrawn.create_round(DIV_A).set_draft_round(
        DIV_A,
        2,
        (Board(1, (P1, P3)),),
        (StandaloneOutcome(P4, StandaloneOutcomeKind.BYE, 100),),
    )
    reinstated = draft.reinstate_player(P2)

    assert _player(reinstated, P2).status is PlayerStatus.ACTIVE
    assert _round(reinstated, 1) == first_before
    assert _round(reinstated, 2).status is RoundStatus.DRAFT
    assert reinstated.state_version == draft.state_version + 1

    with pytest.raises(RoundNotReadyError) as exc_info:
        reinstated.start_round(DIV_A, 2)
    assert str(P2) in exc_info.value.reasons[0]

    corrected_draft = reinstated.set_draft_round(DIV_A, 2, (Board(1, (P1, P3)), Board(2, (P2, P4))))
    started = corrected_draft.start_round(DIV_A, 2)
    assert _round(started, 2).status is RoundStatus.IN_PROGRESS

    with pytest.raises(PlayerStatusError):
        started.reinstate_player(P2)


def test_repair_can_add_a_reinstated_player_to_an_earlier_round() -> None:
    tournament = _started_tournament(5).withdraw_player(P5)
    tournament = _create_started_round(tournament, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    tournament = tournament.record_no_show(DIV_A, 1, 1, P2)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 400, 300)
    assert _round(tournament, 1).status is RoundStatus.COMPLETED
    initial_participants = _round(tournament, 1).participants
    assert initial_participants is not None
    assert P5 not in initial_participants
    completed_game_board = _board(tournament, 1, 2)

    reinstated = tournament.reinstate_player(P5)
    assert _round(reinstated, 1) == _round(tournament, 1)

    repaired = reinstated.repair_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P5)),
            completed_game_board,
        ),
        (StandaloneOutcome(P2, StandaloneOutcomeKind.BYE, 100),),
    )

    round_ = _round(repaired, 1)
    assert round_.participants == (P1, P2, P3, P4, P5)
    assert round_.status is RoundStatus.IN_PROGRESS
    assert _board(repaired, 1, 1).players == (P1, P5)
    assert _board(repaired, 1, 2) == completed_game_board
    assert round_.standalone_outcomes == (StandaloneOutcome(P2, StandaloneOutcomeKind.BYE, 100),)

    finished = repaired.record_game_result(DIV_A, 1, 1, 380, 370)
    assert _round(finished, 1).status is RoundStatus.COMPLETED


def test_withdrawal_keeps_no_show_outcome_already_recorded_on_a_board() -> None:
    tournament = _started_tournament(4)
    tournament = _create_started_round(tournament, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    tournament = tournament.record_no_show(DIV_A, 1, 1, P2)
    before = _round(tournament, 1)

    withdrawn = tournament.withdraw_player(P1)

    assert _round(withdrawn, 1) == before
    assert _board(withdrawn, 1, 1).outcome == ByeForfeitOutcome(P1, 100, -100)
    assert _player(withdrawn, P1).status is PlayerStatus.WITHDRAWN
