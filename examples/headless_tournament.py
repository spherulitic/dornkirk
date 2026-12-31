"""Run a small two-round tournament in a SQLite file.

Usage:
    uv run python examples/headless_tournament.py /tmp/dornkirk-tournament.db
"""

import sys
from pathlib import Path

from dornkirk.application import (
    Actor,
    ChangeSource,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    PlayerDetails,
    PlayerId,
    RulesetRef,
    Tournament,
    WespaValidation,
    WespaValidationStatus,
)
from dornkirk.storage import SqliteTournamentRepository, TournamentStorageError

HUMAN = RequestContext(Actor("local-director", "Local Tournament Director"), ChangeSource.HUMAN)


def _demo_player(name: str) -> PlayerDetails:
    """Offline example players are pre-confirmed synthetic data."""

    return PlayerDetails(
        name=name,
        wespa_validation=WespaValidation(status=WespaValidationStatus.CONFIRMED_NEW),
    )


def _player_id(tournament: Tournament, name: str) -> PlayerId:
    for division in tournament.divisions:
        for player in division.players:
            if player.details.name == name:
                return player.id
    raise AssertionError(f"Player {name!r} was not found.")


def build_example(path: Path) -> int:
    """Create, play, complete, and print standings for a two-round event."""
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Dornkirk Friday Swiss",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=2,
            context=HUMAN,
        )
        tournament = service.add_division("Open", context=HUMAN)
        division_id = tournament.divisions[0].id
        for name in ("Alice Example", "Bob Example", "Cara Example", "Dan Example"):
            tournament = service.add_player(
                division_id,
                _demo_player(name),
                context=HUMAN,
            )
        service.start_tournament(context=HUMAN)

        alice = _player_id(tournament, "Alice Example")
        bob = _player_id(tournament, "Bob Example")
        cara = _player_id(tournament, "Cara Example")
        dan = _player_id(tournament, "Dan Example")

        service.create_round(division_id, context=HUMAN)
        service.set_draft_round(
            division_id,
            1,
            (
                Board(1, (alice, bob), first_player_id=alice),
                Board(2, (cara, dan), first_player_id=cara),
            ),
            context=HUMAN,
        )
        service.start_round(division_id, 1, context=HUMAN)
        service.record_game_result(division_id, 1, 1, 410, 350, context=HUMAN)
        service.record_game_result(division_id, 1, 2, 360, 360, context=HUMAN)

        service.create_round(division_id, context=HUMAN)
        service.set_draft_round(
            division_id,
            2,
            (
                Board(1, (alice, cara), first_player_id=alice),
                Board(2, (bob, dan), first_player_id=bob),
            ),
            context=HUMAN,
        )
        service.start_round(division_id, 2, context=HUMAN)
        service.record_game_result(division_id, 2, 1, 340, 380, context=HUMAN)
        service.record_game_result(division_id, 2, 2, 400, 320, context=HUMAN)

        completed = service.complete_tournament(context=HUMAN)
        standings = service.get_division_standings(division_id)
        history_count = len(service.audit_history())

    print(
        f"Completed {completed.name!r} "
        f"({len(completed.divisions[0].rounds)} rounds, "
        f"{len(completed.divisions[0].players)} players, "
        f"{history_count} audit entries) in {path}"
    )
    print("Standings:")
    for row in standings.rows:
        print(f"{row.rank}. {row.player_name:<16} {row.points} pts  spread {row.spread:+d}")
    return 0


def main(argv: list[str]) -> int:
    """Run the example for the output path supplied on the command line."""
    if len(argv) != 2:
        print(
            "Usage: uv run python examples/headless_tournament.py /path/to/tournament.db",
            file=sys.stderr,
        )
        return 2
    try:
        return build_example(Path(argv[1]))
    except TournamentStorageError as exc:
        print(f"Could not create example tournament: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
