"""Shared real-SQLite fixture builders for TUI tests (public APIs only)."""

from __future__ import annotations

from pathlib import Path

from textual.widgets import DataTable, Static

from dornkirk.application import (
    SEEDED_RANDOM_STRATEGY,
    Actor,
    ChangeSource,
    RequestContext,
    SeededRandomOptions,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    Division,
    Player,
    PlayerDetails,
    PlayerId,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
)
from dornkirk.storage import SqliteTournamentRepository
from tests.support import confirmed_player

FIXTURE_CONTEXT = RequestContext(Actor("fixture-director", "Fixture Director"), ChangeSource.HUMAN)


def _division(tournament: Tournament, name: str) -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"missing division {name!r}")


def _player(tournament: Tournament, division_name: str, name: str) -> Player:
    division = _division(tournament, division_name)
    for player in division.players:
        if player.details.name == name:
            return player
    raise AssertionError(f"missing player {name!r} in {division_name!r}")


def _add_players(
    service: TournamentService,
    tournament: Tournament,
    division_name: str,
    entries: list[PlayerDetails],
) -> Tournament:
    division = _division(tournament, division_name)
    for details in entries:
        tournament = service.add_player(
            division.id,
            details,
            context=FIXTURE_CONTEXT,
        )
    return tournament


def create_main_fixture(path: Path) -> None:
    """Create a multi-division in-progress tournament with rich view data.

    Open: round 1 completed (game + standalone bye), round 2 seeded-random
    draft with provenance/seed + bye, round 3 started/in-progress (unresolved
    board + standalone bye). Intermediate: empty draft round 1. Novice: zero
    rounds.
    """

    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="TUI Invitational",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=3,
            context=FIXTURE_CONTEXT,
        )
        for division_name in ("Open", "Intermediate", "Novice"):
            tournament = service.add_division(division_name, context=FIXTURE_CONTEXT)
        tournament = _add_players(
            service,
            tournament,
            "Open",
            [
                confirmed_player("Alice", "W1", 1800, "USA"),
                confirmed_player("Bob", "W2", 1700, "RSA"),
                confirmed_player("Cara", "W3", 1600, "GBR"),
            ],
        )
        tournament = _add_players(
            service,
            tournament,
            "Intermediate",
            [
                confirmed_player("Dan", None, 1500, "USA"),
                confirmed_player("Eve", None, 1400, "CAN"),
            ],
        )
        tournament = _add_players(
            service,
            tournament,
            "Novice",
            [confirmed_player("Frank", None, 1200)],
        )
        open_id = _division(tournament, "Open").id
        intermediate_id = _division(tournament, "Intermediate").id
        alice: PlayerId = _player(tournament, "Open", "Alice").id
        bob: PlayerId = _player(tournament, "Open", "Bob").id
        cara: PlayerId = _player(tournament, "Open", "Cara").id

        tournament = service.start_tournament(context=FIXTURE_CONTEXT)

        # Open round 1: completed game + standalone bye.
        service.create_round(open_id, context=FIXTURE_CONTEXT)
        service.set_draft_round(
            open_id,
            1,
            (Board(1, (alice, bob), first_player_id=alice),),
            (StandaloneOutcome(cara, StandaloneOutcomeKind.BYE, 100),),
            context=FIXTURE_CONTEXT,
        )
        service.start_round(open_id, 1, context=FIXTURE_CONTEXT)
        service.record_game_result(
            open_id,
            1,
            1,
            450,
            380,
            context=FIXTURE_CONTEXT,
        )

        # Open round 2: seeded-random draft with provenance and an odd-field bye.
        service.create_round(open_id, context=FIXTURE_CONTEXT)
        service.pair_round(
            open_id,
            2,
            SEEDED_RANDOM_STRATEGY,
            SeededRandomOptions(),
            context=FIXTURE_CONTEXT,
            seed=42,
        )

        # Open round 3: started/in-progress with unresolved board and bye.
        service.create_round(open_id, context=FIXTURE_CONTEXT)
        service.set_draft_round(
            open_id,
            3,
            (Board(1, (bob, cara), first_player_id=bob),),
            (StandaloneOutcome(alice, StandaloneOutcomeKind.BYE, 100),),
            context=FIXTURE_CONTEXT,
        )
        service.start_round(open_id, 3, context=FIXTURE_CONTEXT)

        # Intermediate round 1: empty draft (no boards/standalone outcomes).
        service.create_round(intermediate_id, context=FIXTURE_CONTEXT)
        # Novice deliberately has zero rounds.


def create_fast_score_fixture(path: Path) -> None:
    """Create an in-progress tournament with one started round of three open boards."""

    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Fast Score Open",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=2,
            context=FIXTURE_CONTEXT,
        )
        tournament = service.add_division("Open", context=FIXTURE_CONTEXT)
        division = _division(tournament, "Open")
        for index, name in enumerate(
            ("Alice", "Bob", "Cara", "Dan", "Eve", "Frank"),
            start=1,
        ):
            tournament = service.add_player(
                division.id,
                confirmed_player(name, wespa_id=f"W{index}", rating=1800 - index * 10),
                context=FIXTURE_CONTEXT,
            )
        tournament = service.start_tournament(context=FIXTURE_CONTEXT)
        alice = _player(tournament, "Open", "Alice").id
        bob = _player(tournament, "Open", "Bob").id
        cara = _player(tournament, "Open", "Cara").id
        dan = _player(tournament, "Open", "Dan").id
        eve = _player(tournament, "Open", "Eve").id
        frank = _player(tournament, "Open", "Frank").id
        service.create_round(division.id, context=FIXTURE_CONTEXT)
        service.set_draft_round(
            division.id,
            1,
            (
                Board(1, (alice, bob), first_player_id=alice),
                Board(2, (cara, dan), first_player_id=cara),
                Board(3, (eve, frank), first_player_id=eve),
            ),
            context=FIXTURE_CONTEXT,
        )
        service.start_round(division.id, 1, context=FIXTURE_CONTEXT)


def create_zero_round_fixture(path: Path) -> None:
    """Create a setup-stage tournament with one division/player and zero rounds."""

    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Zero Round Setup",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=2,
            context=FIXTURE_CONTEXT,
        )
        tournament = service.add_division("Solo", context=FIXTURE_CONTEXT)
        division = _division(tournament, "Solo")
        service.add_player(
            division.id,
            confirmed_player("Solo Player", rating=1234),
            context=FIXTURE_CONTEXT,
        )


def create_no_division_fixture(path: Path) -> None:
    """Create a valid tournament database with no divisions or rounds."""

    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        service.create_tournament(
            name="No Divisions Yet",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=2,
            context=FIXTURE_CONTEXT,
        )


def create_unsupported_ruleset_fixture(path: Path) -> None:
    """Create a tournament whose ruleset has no registered standings profile."""

    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Unsupported Ruleset",
            ruleset=RulesetRef("custom", "9"),
            planned_rounds=1,
            context=FIXTURE_CONTEXT,
        )
        tournament = service.add_division("Open", context=FIXTURE_CONTEXT)
        division = _division(tournament, "Open")
        service.add_player(
            division.id,
            confirmed_player("Alice"),
            context=FIXTURE_CONTEXT,
        )


def static_text(static: Static) -> str:
    return str(static.content)


def table_rows(table: DataTable[str]) -> list[tuple[str, ...]]:
    return [
        tuple(str(cell) for cell in table.get_row_at(index)) for index in range(table.row_count)
    ]


def create_conversation_fixture(path: Path) -> None:
    """Create an in-progress Open division plus a duplicate-name division.

    Open has six players and one started round with three unresolved boards;
    Intermediate provides a second "Alice"/"Bob" pair for deterministic
    ambiguous-reference clarification tests. Planned rounds is two so assistant
    proposals can create/pair/start the next round.
    """

    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Conversation Open",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=2,
            context=FIXTURE_CONTEXT,
        )
        tournament = service.add_division("Open", context=FIXTURE_CONTEXT)
        tournament = service.add_division("Intermediate", context=FIXTURE_CONTEXT)
        tournament = _add_players(
            service,
            tournament,
            "Open",
            [
                confirmed_player("Alice", "W1", 1800, "USA"),
                confirmed_player("Bob", "W2", 1700, "RSA"),
                confirmed_player("Cara", "W3", 1600, "GBR"),
                confirmed_player("Dan", "W4", 1500, "USA"),
                confirmed_player("Eve", "W5", 1400, "CAN"),
                confirmed_player("Frank", "W6", 1300, "AUS"),
            ],
        )
        tournament = _add_players(
            service,
            tournament,
            "Intermediate",
            [confirmed_player("Alice"), confirmed_player("Bob")],
        )
        open_id = _division(tournament, "Open").id
        alice: PlayerId = _player(tournament, "Open", "Alice").id
        bob: PlayerId = _player(tournament, "Open", "Bob").id
        cara: PlayerId = _player(tournament, "Open", "Cara").id
        dan: PlayerId = _player(tournament, "Open", "Dan").id
        eve: PlayerId = _player(tournament, "Open", "Eve").id
        frank: PlayerId = _player(tournament, "Open", "Frank").id
        service.start_tournament(context=FIXTURE_CONTEXT)
        service.create_round(open_id, context=FIXTURE_CONTEXT)
        service.set_draft_round(
            open_id,
            1,
            (
                Board(1, (alice, bob), first_player_id=alice),
                Board(2, (cara, dan), first_player_id=cara),
                Board(3, (eve, frank), first_player_id=eve),
            ),
            context=FIXTURE_CONTEXT,
        )
        service.start_round(open_id, 1, context=FIXTURE_CONTEXT)
