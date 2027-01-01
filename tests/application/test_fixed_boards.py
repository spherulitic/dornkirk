"""Application tests for fixed board assignments in pairing and persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from dornkirk.application import (
    ROUND_ROBIN_STRATEGY,
    Actor,
    ChangeSource,
    InMemoryTournamentRepository,
    RequestContext,
    RoundRobinOptions,
    TournamentService,
)
from dornkirk.domain import (
    DivisionId,
    InvalidValueError,
    Player,
    PlayerId,
    RulesetRef,
    TournamentId,
)
from tests.support import confirmed_player

NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
RULESET = RulesetRef("wespa", "0.1")


class FixedClock:
    def now(self) -> datetime:
        return NOW


class SequentialIdGenerator:
    def __init__(self) -> None:
        self._division = 2000
        self._player = 3000

    def new_tournament_id(self) -> TournamentId:
        return TournamentId(UUID(int=1001))

    def new_division_id(self) -> DivisionId:
        self._division += 1
        return DivisionId(UUID(int=self._division))

    def new_player_id(self) -> PlayerId:
        self._player += 1
        return PlayerId(UUID(int=self._player))


def _service() -> TournamentService:
    return TournamentService(
        InMemoryTournamentRepository(),
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )


def _started(
    names: tuple[str, ...], *, planned_rounds: int = 3
) -> tuple[TournamentService, DivisionId, dict[str, Player]]:
    service = _service()
    service.create_tournament(
        name="Fixed Board Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division = tournament.divisions[0]
    for index, name in enumerate(names, start=1):
        service.add_player(
            division.id,
            confirmed_player(name, wespa_id=f"W{index}", rating=1900 - index * 10),
            context=HUMAN,
        )
    service.start_tournament(context=HUMAN)
    tournament = service.get_tournament()
    players = {player.details.name: player for player in tournament.divisions[0].players}
    return service, tournament.divisions[0].id, players


def _pair(service: TournamentService, division_id: DivisionId, round_number: int) -> None:
    service.create_round(division_id, round_number=round_number, context=HUMAN)
    service.pair_round(
        division_id,
        round_number,
        ROUND_ROBIN_STRATEGY,
        RoundRobinOptions(),
        context=HUMAN,
    )


def test_fixed_board_places_player_on_same_board_every_round() -> None:
    service, division_id, players = _started(
        ("Alice", "Bob", "Cara", "Dan", "Eve", "Frank"), planned_rounds=5
    )
    randi = players["Alice"]
    service.assign_player_board(randi.id, 4, context=HUMAN)
    for round_number in range(1, 6):
        _pair(service, division_id, round_number)
        round_ = service.get_round(division_id, round_number)
        games = [board for board in round_.boards if randi.id in board.players]
        assert len(games) == 1
        assert games[0].number == 4
        other_numbers = {board.number for board in round_.boards if board is not games[0]}
        assert 4 not in other_numbers
        assert other_numbers <= {1, 2, 3, 5, 6, 7}
    entry = next(
        entry
        for entry in reversed(service.audit_history())
        if entry.operation == "player.assign_board"
    )
    assert entry.details_dict()["fixed_board_number"] == 4


def test_two_assigned_players_default_to_second_players_board_and_allow_choice() -> None:
    service, division_id, players = _started(("Alice", "Bob", "Cara", "Dan"), planned_rounds=3)
    alice = players["Alice"]
    bob = players["Bob"]
    service.assign_player_board(alice.id, 4, context=HUMAN)
    service.assign_player_board(bob.id, 2, context=HUMAN)
    meeting_round = 0
    meeting = None
    for round_number in range(1, 4):
        _pair(service, division_id, round_number)
        round_ = service.get_round(division_id, round_number)
        found = next(
            (
                board
                for board in round_.boards
                if alice.id in board.players and bob.id in board.players
            ),
            None,
        )
        if found is not None:
            meeting_round = round_number
            meeting = found
            break
    assert meeting is not None
    second = (
        meeting.players[1] if meeting.first_player_id == meeting.players[0] else meeting.players[0]
    )
    second_board = 4 if second == alice.id else 2
    other_board = 2 if second == alice.id else 4
    assert meeting.number == second_board
    round_ = service.get_round(division_id, meeting_round)
    other_game = next(board for board in round_.boards if board is not meeting)
    assert other_game.number not in {2, 4}

    moved = service.set_draft_board_number(
        division_id,
        meeting_round,
        meeting.number,
        other_board,
        context=HUMAN,
    )
    moved_meeting = next(
        board
        for board in moved.divisions[0].rounds[meeting_round - 1].boards
        if alice.id in board.players and bob.id in board.players
    )
    assert moved_meeting.number == other_board
    with pytest.raises(InvalidValueError, match="fixed board"):
        service.set_draft_board_number(
            division_id,
            meeting_round,
            other_board,
            3,
            context=HUMAN,
        )


def test_clear_player_board_unreserves_number_for_future_pairings() -> None:
    service, division_id, players = _started(("Alice", "Bob", "Cara", "Dan"), planned_rounds=1)
    alice = players["Alice"]
    service.assign_player_board(alice.id, 4, context=HUMAN)
    service.clear_player_board(alice.id, context=HUMAN)
    assert service.get_tournament().divisions[0].players[0].fixed_board_number is None
    _pair(service, division_id, 1)
    round_ = service.get_round(division_id, 1)
    assert [board.number for board in round_.boards] == [1, 2]
