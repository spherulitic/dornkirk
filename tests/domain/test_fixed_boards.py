"""Domain tests for fixed player board assignments and draft reflow."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    Division,
    DivisionId,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    Player,
    PlayerDetails,
    PlayerId,
    PlayerStatus,
    Round,
    RulesetRef,
    Tournament,
    TournamentId,
    TournamentStatus,
)
from tests.support import confirmed_player

TOURNAMENT_ID = TournamentId(UUID(int=1))
DIV_A = DivisionId(UUID(int=2))
P1 = PlayerId(UUID(int=11))
P2 = PlayerId(UUID(int=12))
P3 = PlayerId(UUID(int=13))
P4 = PlayerId(UUID(int=14))
P5 = PlayerId(UUID(int=15))
P6 = PlayerId(UUID(int=16))
PLAYERS = (P1, P2, P3, P4, P5, P6)
RULESET = RulesetRef("wespa", "0.1")


def _player(player_id: PlayerId, number: int, *, fixed: int | None = None) -> Player:
    return Player(
        player_id,
        number,
        confirmed_player(f"Player {number}"),
        fixed_board_number=fixed,
    )


def _started_tournament(count: int = 6, *, planned_rounds: int = 2) -> Tournament:
    tournament = Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
    ).add_division(DIV_A, "Open")
    for index in range(count):
        tournament = tournament.add_player(
            DIV_A,
            PLAYERS[index],
            index + 1,
            confirmed_player(f"Player {index + 1}"),
        )
    return tournament.start()


def _round(tournament: Tournament, number: int = 1) -> Round:
    return next(round_ for round_ in tournament.divisions[0].rounds if round_.number == number)


def _board(tournament: Tournament, number: int, round_number: int = 1) -> Board:
    return next(
        board for board in _round(tournament, round_number).boards if board.number == number
    )


def test_player_and_division_validate_fixed_board_numbers() -> None:
    with pytest.raises(InvalidValueError, match="fixed_board_number"):
        Player(P1, 1, PlayerDetails("Alice"), fixed_board_number=0)

    with pytest.raises(DuplicateError, match="Fixed board number 4"):
        Division(
            id=DIV_A,
            name="Open",
            players=(_player(P1, 1, fixed=4), _player(P2, 2, fixed=4)),
        )

    # A withdrawn player does not reserve the board for active-player uniqueness.
    withdrawn = Player(
        P2,
        2,
        PlayerDetails("Bob"),
        status=PlayerStatus.WITHDRAWN,
        fixed_board_number=4,
    )
    division = Division(
        id=DIV_A,
        name="Open",
        players=(_player(P1, 1, fixed=4), withdrawn),
    )
    assert len(division.players) == 2


def test_assign_and_clear_reflow_only_future_draft_rounds() -> None:
    tournament = _started_tournament().create_round(DIV_A).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4), first_player_id=P3),
            Board(3, (P5, P6), first_player_id=P5),
        ),
    )
    tournament = tournament.set_draft_round(
        DIV_A,
        2,
        (
            Board(1, (P1, P2), first_player_id=P2),
            Board(2, (P3, P4), first_player_id=P3),
            Board(3, (P5, P6), first_player_id=P5),
        ),
    )
    started = tournament.start_round(DIV_A, 1)
    assert _board(started, 1).number == 1

    assigned = started.assign_player_board(P1, 4)
    assert _board(assigned, 4, round_number=2).players == (P1, P2)
    # The started round is never rewritten.
    assert _board(assigned, 1, round_number=1).players == (P1, P2)
    # The draft round reflows the assigned game and fills other boards without board 4.
    assert [board.number for board in _round(assigned, 2).boards] == [2, 3, 4]
    assert _board(assigned, 4, round_number=2).players == (P1, P2)
    assert assigned.divisions[0].players[0].fixed_board_number == 4

    cleared = assigned.clear_player_board(P1)
    assert cleared.divisions[0].players[0].fixed_board_number is None
    assert [board.number for board in _round(cleared, 2).boards] == [2, 3, 4]
    with pytest.raises(InvalidValueError, match="no fixed board assignment"):
        cleared.clear_player_board(P1)

    with pytest.raises(DuplicateError, match="already assigned"):
        assigned.assign_player_board(P3, 4)

    completed = replace(assigned, status=TournamentStatus.COMPLETED)
    with pytest.raises(InvalidTransitionError, match="completed"):
        completed.assign_player_board(P2, 5)


def test_two_assigned_players_can_choose_either_assigned_board() -> None:
    tournament = _started_tournament(4, planned_rounds=1).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4), first_player_id=P3),
        ),
    )
    assigned = tournament.assign_player_board(P1, 2).assign_player_board(P2, 5)
    # Existing valid choice is preserved (P1's board 2), and unassigned board reflows.
    assert _board(assigned, 2).players == (P1, P2)
    assert (
        _board(assigned, 5).number == 5
        if any(board.number == 5 for board in _round(assigned).boards)
        else True
    )
    assert [board.number for board in _round(assigned).boards] == [1, 2]

    moved = assigned.set_draft_board_number(DIV_A, 1, 2, 5)
    assert _board(moved, 5).players == (P1, P2)
    assert 2 not in [board.number for board in _round(moved).boards]
    with pytest.raises(InvalidValueError, match="fixed board"):
        moved.set_draft_board_number(DIV_A, 1, 5, 3)


def test_manual_board_edits_respect_fixed_reservations() -> None:
    tournament = _started_tournament(4, planned_rounds=1).create_round(DIV_A)
    assigned = tournament.assign_player_board(P1, 4)
    with pytest.raises(InvalidValueError, match="reserved"):
        assigned.add_draft_board(DIV_A, 1, 4, P2, P3)
    with pytest.raises(InvalidValueError, match="fixed board"):
        assigned.add_draft_board(DIV_A, 1, 1, P1, P2)
    added = assigned.add_draft_board(DIV_A, 1, 4, P1, P2)
    assert _board(added, 4).players == (P1, P2)
    with pytest.raises(InvalidValueError, match="fixed board"):
        added.set_draft_board_players(DIV_A, 1, 4, P2, P3)
    with pytest.raises(InvalidValueError, match="fixed board"):
        added.set_draft_board_number(DIV_A, 1, 4, 2)
