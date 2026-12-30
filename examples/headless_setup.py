"""Create and start a small tournament in a SQLite file.

Usage:
    uv run python examples/headless_setup.py /tmp/dornkirk-example.db
"""

import sys
from pathlib import Path

from dornkirk.application import (
    Actor,
    ChangeSource,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import PlayerDetails, RulesetRef
from dornkirk.storage import SqliteTournamentRepository, TournamentStorageError

HUMAN = RequestContext(Actor("local-director", "Local Tournament Director"), ChangeSource.HUMAN)


def build_example(path: Path) -> int:
    """Create a two-player tournament at path and start it."""
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Dornkirk Club Championship",
            ruleset=RulesetRef("wespa", "2026.1"),
            planned_rounds=6,
            context=HUMAN,
        )
        tournament = service.add_division("Open", context=HUMAN)
        division_id = tournament.divisions[0].id
        tournament = service.add_player(
            division_id,
            PlayerDetails("Alice Example", "W1001", 1750, "USA"),
            context=HUMAN,
        )
        tournament = service.add_player(
            division_id,
            PlayerDetails("Bob Example", "W1002", 1680, "CAN"),
            context=HUMAN,
        )
        started = service.start_tournament(context=HUMAN)
        history = service.audit_history()

    print(
        f"Created and started {started.name!r} "
        f"({len(started.divisions)} division, {len(tournament.divisions[0].players)} players, "
        f"{len(history)} audit entries) in {path}"
    )
    return 0


def main(argv: list[str]) -> int:
    """Run the example for the output path supplied on the command line."""
    if len(argv) != 2:
        print(
            "Usage: uv run python examples/headless_setup.py /path/to/tournament.db",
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
