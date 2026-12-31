"""Pair three rounds with the baseline strategies in a SQLite file.

Usage:
    uv run python examples/pairing.py /tmp/dornkirk-pairing.db
"""

import sys
from collections.abc import Mapping
from pathlib import Path

from dornkirk.application import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    Actor,
    ChangeSource,
    ManualBoard,
    ManualOptions,
    RequestContext,
    RoundRobinOptions,
    SeededRandomOptions,
    TournamentService,
)
from dornkirk.domain import (
    DivisionId,
    PlayerDetails,
    PlayerId,
    Round,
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


def _print_round(round_: Round, names: Mapping[PlayerId, str]) -> None:
    provenance = round_.pairing_provenance
    if provenance is None:
        raise AssertionError(f"Round {round_.number} has no pairing provenance.")
    seed_text = "" if provenance.seed is None else f", seed {provenance.seed}"
    print(f"Round {round_.number}: {provenance.strategy_identifier}{seed_text}")
    for board in round_.boards:
        first = "" if board.first_player_id is None else names[board.first_player_id]
        print(
            f"  Board {board.number}: {names[board.players[0]]} vs "
            f"{names[board.players[1]]} (first: {first})"
        )
    for outcome in round_.standalone_outcomes:
        print(
            f"  {outcome.kind.value.title()}: {names[outcome.player_id]} "
            f"(spread {outcome.spread:+d})"
        )


def _record_draw_results(
    service: TournamentService, division_id: DivisionId, round_number: int
) -> None:
    round_ = service.get_round(division_id, round_number)
    for index, board in enumerate(round_.boards):
        service.record_game_result(
            division_id,
            round_number,
            board.number,
            410 - 15 * index,
            350,
            context=HUMAN,
        )


def build_example(path: Path) -> int:
    """Create, pair, play, complete, and print a three-round event."""
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Dornkirk Pairing Night",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=3,
            default_bye_spread=75,
            context=HUMAN,
        )
        tournament = service.add_division("Open", context=HUMAN)
        division_id = tournament.divisions[0].id
        for name in ("Alice Example", "Bob Example", "Cara Example", "Dan Example", "Eve Example"):
            tournament = service.add_player(
                division_id,
                _demo_player(name),
                context=HUMAN,
            )
        service.start_tournament(context=HUMAN)
        names = {player.id: player.details.name for player in tournament.divisions[0].players}
        alice = _player_id(tournament, "Alice Example")
        bob = _player_id(tournament, "Bob Example")
        cara = _player_id(tournament, "Cara Example")
        dan = _player_id(tournament, "Dan Example")
        eve = _player_id(tournament, "Eve Example")

        service.create_round(division_id, context=HUMAN)
        service.pair_round(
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
        _print_round(service.get_round(division_id, 1), names)
        service.start_round(division_id, 1, context=HUMAN)
        _record_draw_results(service, division_id, 1)

        service.create_round(division_id, context=HUMAN)
        service.pair_round(
            division_id,
            2,
            strategy=SEEDED_RANDOM_STRATEGY,
            options=SeededRandomOptions(),
            seed=2026,
            context=HUMAN,
        )
        _print_round(service.get_round(division_id, 2), names)
        service.start_round(division_id, 2, context=HUMAN)
        _record_draw_results(service, division_id, 2)

        service.create_round(division_id, context=HUMAN)
        service.pair_round(
            division_id,
            3,
            strategy=ROUND_ROBIN_STRATEGY,
            options=RoundRobinOptions(),
            context=HUMAN,
        )
        _print_round(service.get_round(division_id, 3), names)
        service.start_round(division_id, 3, context=HUMAN)
        _record_draw_results(service, division_id, 3)

        completed = service.complete_tournament(context=HUMAN)
        history_count = len(service.audit_history())

    print(
        f"Completed {completed.name!r} "
        f"({len(completed.divisions[0].rounds)} paired rounds, "
        f"{history_count} audit entries) in {path}"
    )
    return 0


def main(argv: list[str]) -> int:
    """Run the example for the output path supplied on the command line."""
    if len(argv) != 2:
        print(
            "Usage: uv run python examples/pairing.py /path/to/tournament.db",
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
