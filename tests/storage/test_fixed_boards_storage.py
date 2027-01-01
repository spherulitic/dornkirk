"""SQLite round-trip and constraint coverage for fixed board assignments."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from dornkirk.application import Actor, ChangeSource, RequestContext, TournamentService
from dornkirk.domain import RulesetRef
from dornkirk.storage import SqliteTournamentRepository
from tests.support import confirmed_player

HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
RULESET = RulesetRef("wespa", "0.1")


def test_fixed_board_assignment_round_trips_and_is_uniquely_constrained(tmp_path: Path) -> None:
    path = tmp_path / "fixed.db"
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Fixed Storage",
            ruleset=RULESET,
            planned_rounds=1,
            context=HUMAN,
        )
        division = service.add_division("Open", context=HUMAN).divisions[0]
        for index in (1, 2):
            service.add_player(
                division.id,
                confirmed_player(f"Player {index}", wespa_id=f"W{index}"),
                context=HUMAN,
            )
        tournament = service.get_tournament()
        alice, bob = tournament.divisions[0].players
        service.assign_player_board(alice.id, 4, context=HUMAN)
        service.assign_player_board(bob.id, 5, context=HUMAN)
        started = service.start_tournament(context=HUMAN)
        assert started.divisions[0].players[0].fixed_board_number == 4
        assert started.divisions[0].players[1].fixed_board_number == 5

    with SqliteTournamentRepository.open(path) as repository:
        reopened = TournamentService(repository)
        players = reopened.get_tournament().divisions[0].players
        assert [(player.details.name, player.fixed_board_number) for player in players] == [
            ("Player 1", 4),
            ("Player 2", 5),
        ]
        assign_entry = next(
            entry for entry in reopened.audit_history() if entry.operation == "player.assign_board"
        )
        assert assign_entry.timestamp.tzinfo is not None
        assert assign_entry.details_dict()["fixed_board_number"] == 4

    connection = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE players SET fixed_board_number = 4 WHERE display_number = 2")
    finally:
        connection.close()
