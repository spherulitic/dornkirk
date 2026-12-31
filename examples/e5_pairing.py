"""Demonstrate the E5 pairing strategies in a SQLite file.

Usage:
    uv run python examples/e5_pairing.py /tmp/dornkirk-e5-pairing.db

The example plays a three-round event with three divisions:
* Hill: King-of-the-Hill and Queen-of-the-Hill ranked pairing.
* Swiss: a hard repeat-cap refusal followed by an explicit repeat increase,
  plus a pre-tournament as-of snapshot.
* Quartile: one fixed three-round block with continuation from the block-start
  snapshot.
"""

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from dornkirk.application import (
    KING_OF_THE_HILL_STRATEGY,
    QUARTILE_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    SWISS_STRATEGY,
    Actor,
    ChangeSource,
    KingOfTheHillOptions,
    PairingError,
    PairingOptions,
    QuartileOptions,
    QueenOfTheHillOptions,
    RequestContext,
    StrategyRef,
    SwissOptions,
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


def _demo_player(name: str, *, rating: int | None = None) -> PlayerDetails:
    """Offline example players are pre-confirmed synthetic data."""

    return PlayerDetails(
        name=name,
        rating=rating,
        wespa_validation=WespaValidation(status=WespaValidationStatus.CONFIRMED_NEW),
    )


def _division_id(tournament: Tournament, name: str) -> DivisionId:
    for division in tournament.divisions:
        if division.name == name:
            return division.id
    raise AssertionError(f"Division {name!r} was not found.")


def _player_id(tournament: Tournament, division_id: DivisionId, name: str) -> PlayerId:
    for division in tournament.divisions:
        if division.id != division_id:
            continue
        for player in division.players:
            if player.details.name == name:
                return player.id
    raise AssertionError(f"Player {name!r} was not found.")


def _snapshot(round_: Round) -> dict[str, Any]:
    provenance = round_.pairing_provenance
    if provenance is None:
        raise AssertionError(f"Round {round_.number} has no pairing provenance.")
    loaded = json.loads(provenance.input_snapshot)
    if not isinstance(loaded, dict):
        raise AssertionError("Pairing snapshot is not a JSON object.")
    return cast("dict[str, Any]", loaded)


def _print_round(round_: Round, division_name: str, names: Mapping[PlayerId, str]) -> None:
    provenance = round_.pairing_provenance
    if provenance is None:
        raise AssertionError(f"Round {round_.number} has no pairing provenance.")
    snapshot = _snapshot(round_)
    seed_text = "" if provenance.seed is None else f", seed {provenance.seed}"
    details = [f"as_of {snapshot.get('as_of_round')}"]
    options = snapshot.get("options")
    if isinstance(options, dict):
        if "allowed_repeats" in options:
            details.append(f"allowed_repeats={options['allowed_repeats']}")
        if options.get("block_start_round") is not None:
            details.append(f"block_start_round={options['block_start_round']}")
    print(
        f"Round {division_name}/{round_.number}: "
        f"{provenance.strategy_identifier}{seed_text}, {', '.join(details)}"
    )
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


def _play_round(service: TournamentService, division_id: DivisionId, round_number: int) -> None:
    service.start_round(division_id, round_number, context=HUMAN)
    round_ = service.get_round(division_id, round_number)
    for board in round_.boards:
        service.record_game_result(
            division_id,
            round_number,
            board.number,
            410,
            350,
            context=HUMAN,
        )


def build_example(path: Path) -> int:
    """Create, pair, play, complete, and print a three-round E5 event."""
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        service.create_tournament(
            name="Dornkirk E5 Pairing Night",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=3,
            default_bye_spread=75,
            context=HUMAN,
        )
        rosters: dict[str, tuple[tuple[str, int | None], ...]] = {
            "Hill": (
                ("Hana Hill", 1900),
                ("Hugo Hill", 1800),
                ("Hedy Hill", 1700),
                ("Hank Hill", 1600),
                ("Hope Hill", 1500),
                ("Hugh Hill", 1400),
            ),
            "Swiss": (
                ("Sam Swiss", 1800),
                ("Sara Swiss", 1700),
            ),
            "Quartile": tuple(
                (f"Quinn Quartile {number:02d}", 2000 - number * 25) for number in range(1, 12)
            ),
        }
        names_by_division: dict[DivisionId, dict[PlayerId, str]] = {}
        division_ids: dict[str, DivisionId] = {}
        for division_name, players in rosters.items():
            tournament = service.add_division(division_name, context=HUMAN)
            division_id = _division_id(tournament, division_name)
            division_ids[division_name] = division_id
            names: dict[PlayerId, str] = {}
            for player_name, rating in players:
                tournament = service.add_player(
                    division_id,
                    _demo_player(player_name, rating=rating),
                    context=HUMAN,
                )
                names[_player_id(tournament, division_id, player_name)] = player_name
            names_by_division[division_id] = names
        service.start_tournament(context=HUMAN)

        # Hill: KOTH, QOTH, KOTH ranked position pairing.
        hill_id = division_ids["Hill"]
        hill_strategies: tuple[tuple[StrategyRef, PairingOptions], ...] = (
            (KING_OF_THE_HILL_STRATEGY, KingOfTheHillOptions()),
            (QUEEN_OF_THE_HILL_STRATEGY, QueenOfTheHillOptions()),
            (KING_OF_THE_HILL_STRATEGY, KingOfTheHillOptions()),
        )
        for round_number, (strategy, options) in enumerate(hill_strategies, start=1):
            service.create_round(hill_id, context=HUMAN)
            service.pair_round(
                hill_id,
                round_number,
                strategy=strategy,
                options=options,
                seed=2026,
                context=HUMAN,
            )
            _print_round(
                service.get_round(hill_id, round_number),
                "Hill",
                names_by_division[hill_id],
            )
            _play_round(service, hill_id, round_number)

        # Swiss: repeat refusal with the default cap, explicit increase, and as-of 0.
        swiss_id = division_ids["Swiss"]
        service.create_round(swiss_id, context=HUMAN)
        service.pair_round(
            swiss_id,
            1,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=0),
            seed=7,
            as_of_round=0,
            context=HUMAN,
        )
        _print_round(
            service.get_round(swiss_id, 1),
            "Swiss",
            names_by_division[swiss_id],
        )
        _play_round(service, swiss_id, 1)

        service.create_round(swiss_id, context=HUMAN)
        try:
            service.pair_round(
                swiss_id,
                2,
                strategy=SWISS_STRATEGY,
                options=SwissOptions(allowed_repeats=0),
                seed=8,
                as_of_round=1,
                context=HUMAN,
            )
        except PairingError as exc:
            print(f"Swiss repeat cap refused at round 2: {exc.diagnostics[0].code.value}")
        service.pair_round(
            swiss_id,
            2,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=1),
            seed=8,
            as_of_round=1,
            context=HUMAN,
        )
        _print_round(
            service.get_round(swiss_id, 2),
            "Swiss",
            names_by_division[swiss_id],
        )
        _play_round(service, swiss_id, 2)

        service.create_round(swiss_id, context=HUMAN)
        service.pair_round(
            swiss_id,
            3,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=0),
            seed=9,
            as_of_round=0,
            context=HUMAN,
        )
        _print_round(
            service.get_round(swiss_id, 3),
            "Swiss",
            names_by_division[swiss_id],
        )
        _play_round(service, swiss_id, 3)

        # Quartile: fixed groups and schedules for rounds 1-3 from block-start snapshot 0.
        quartile_id = division_ids["Quartile"]
        for round_number in (1, 2, 3):
            service.create_round(quartile_id, context=HUMAN)
            options = (
                QuartileOptions() if round_number == 1 else QuartileOptions(block_start_round=1)
            )
            service.pair_round(
                quartile_id,
                round_number,
                strategy=QUARTILE_STRATEGY,
                options=options,
                seed=2026,
                as_of_round=0,
                context=HUMAN,
            )
            _print_round(
                service.get_round(quartile_id, round_number),
                "Quartile",
                names_by_division[quartile_id],
            )
            _play_round(service, quartile_id, round_number)

        completed = service.complete_tournament(context=HUMAN)
        history_count = len(service.audit_history())

    print(
        f"Completed {completed.name!r} "
        f"({len(completed.divisions)} divisions, "
        f"{sum(len(division.rounds) for division in completed.divisions)} paired rounds, "
        f"{history_count} audit entries) in {path}"
    )
    return 0


def main(argv: list[str]) -> int:
    """Run the example for the output path supplied on the command line."""
    if len(argv) != 2:
        print(
            "Usage: uv run python examples/e5_pairing.py /path/to/tournament.db",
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
