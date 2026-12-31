"""Application-facing pairing options and tournament-to-pairing projection."""

from dataclasses import dataclass
from typing import ClassVar, Literal, cast

import dornkirk.pairing as pairing_api
from dornkirk.application.errors import PairingError
from dornkirk.domain import (
    Board,
    Division,
    Player,
    PlayerId,
    PlayerStatus,
    Round,
    RoundStatus,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
)
from dornkirk.pairing import (
    KING_OF_THE_HILL_STRATEGY,
    MANUAL_STRATEGY,
    QUARTILE_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    SWISS_STRATEGY,
    Diagnostic,
    DiagnosticCode,
    DiagnosticValue,
    KingOfTheHillOptions,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    QuartileOptions,
    QueenOfTheHillOptions,
    RoundRobinOptions,
    SeededRandomOptions,
    StrategyRef,
    SwissOptions,
    validate_pairing,
)
from dornkirk.pairing import ManualBoard as PairingManualBoard
from dornkirk.pairing import ManualOptions as PairingManualOptions
from dornkirk.pairing import PairingOptions as PairingContractOptions
from dornkirk.pairing import RulesetRef as PairingRulesetRef
from dornkirk.rules import calculate_standings, get_profile


@dataclass(frozen=True, slots=True)
class ManualBoard:
    """Application-facing manual board using domain player identifiers.

    The board keeps its ordered player pair and explicit first player. Input is
    intentionally not validated here; the pairing validator reports invalid
    boards as structured diagnostics.
    """

    players: tuple[PlayerId, PlayerId]
    first_player_id: PlayerId


@dataclass(frozen=True, slots=True)
class ManualOptions:
    """Application-facing manual pairing options using domain player identifiers."""

    boards: tuple[ManualBoard, ...] = ()
    byes: tuple[PlayerId, ...] = ()
    kind: ClassVar[Literal["manual"]] = "manual"


type PairingOptions = (
    ManualOptions
    | SeededRandomOptions
    | RoundRobinOptions
    | KingOfTheHillOptions
    | QueenOfTheHillOptions
    | SwissOptions
    | QuartileOptions
)

_RANKING_STRATEGY_IDENTIFIERS = frozenset(
    {
        KING_OF_THE_HILL_STRATEGY.identifier,
        QUEEN_OF_THE_HILL_STRATEGY.identifier,
        SWISS_STRATEGY.identifier,
        QUARTILE_STRATEGY.identifier,
    }
)

__all__ = [
    "KING_OF_THE_HILL_STRATEGY",
    "MANUAL_STRATEGY",
    "QUARTILE_STRATEGY",
    "QUEEN_OF_THE_HILL_STRATEGY",
    "ROUND_ROBIN_STRATEGY",
    "SEEDED_RANDOM_STRATEGY",
    "SWISS_STRATEGY",
    "Diagnostic",
    "DiagnosticCode",
    "DiagnosticValue",
    "KingOfTheHillOptions",
    "ManualBoard",
    "ManualOptions",
    "PairingOptions",
    "QuartileOptions",
    "QueenOfTheHillOptions",
    "RoundRobinOptions",
    "SeededRandomOptions",
    "StrategyRef",
    "SwissOptions",
    "build_pairing_request",
    "generate_pairing",
    "translate_pairing_result",
]


@dataclass(frozen=True, slots=True)
class _SnapshotStats:
    rank: int
    points_half_units: int = 0
    spread: int = 0
    games: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0
    byes: int = 0
    forfeits: int = 0


def _diagnostic_value(value: object) -> DiagnosticValue:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def _validate_as_of_round(
    division: Division,
    target_round: Round,
    as_of_round: object,
) -> int | None:
    if as_of_round is None:
        return None
    if isinstance(as_of_round, bool) or not isinstance(as_of_round, int):
        raise PairingError(
            (
                Diagnostic(
                    code=DiagnosticCode.INVALID_AS_OF_ROUND,
                    message="As-of round must be a non-negative integer or None.",
                    context={
                        "as_of_round": _diagnostic_value(as_of_round),
                        "round_number": target_round.number,
                        "reason": "invalid_type",
                    },
                ),
            )
        )
    if as_of_round < 0 or as_of_round >= target_round.number:
        raise PairingError(
            (
                Diagnostic(
                    code=DiagnosticCode.INVALID_AS_OF_ROUND,
                    message=(
                        f"As-of round must satisfy 0 <= as_of_round < {target_round.number}; "
                        f"got {as_of_round}."
                    ),
                    context={
                        "as_of_round": as_of_round,
                        "round_number": target_round.number,
                        "reason": "out_of_range",
                    },
                ),
            )
        )
    if as_of_round > 0:
        referenced = next(
            (round_ for round_ in division.rounds if round_.number == as_of_round),
            None,
        )
        if referenced is None:
            raise PairingError(
                (
                    Diagnostic(
                        code=DiagnosticCode.INVALID_AS_OF_ROUND,
                        message=f"As-of round {as_of_round} does not exist in this division.",
                        context={
                            "as_of_round": as_of_round,
                            "round_number": target_round.number,
                            "reason": "round_not_found",
                        },
                    ),
                )
            )
        if referenced.status is RoundStatus.DRAFT:
            raise PairingError(
                (
                    Diagnostic(
                        code=DiagnosticCode.INVALID_AS_OF_ROUND,
                        message=(
                            f"As-of round {as_of_round} must be started or completed, not draft."
                        ),
                        context={
                            "as_of_round": as_of_round,
                            "round_number": target_round.number,
                            "round_status": referenced.status.value,
                            "reason": "round_not_started",
                        },
                    ),
                )
            )
    return as_of_round


def _seeding_ranks(players: tuple[Player, ...]) -> dict[PlayerId, int]:
    ordered = sorted(
        players,
        key=lambda player: (
            player.details.rating is None,
            -(player.details.rating or 0),
            player.display_number,
            str(player.id),
        ),
    )
    ranks: dict[PlayerId, int] = {}
    previous_rating: object = object()
    previous_rank = 0
    for position, player in enumerate(ordered, start=1):
        rating = player.details.rating
        if position == 1 or rating != previous_rating:
            previous_rating = rating
            previous_rank = position
        ranks[player.id] = previous_rank
    return ranks


def _included_rounds(
    division: Division,
    as_of_round: int | None,
) -> tuple[Round, ...]:
    if as_of_round == 0:
        return ()
    return tuple(
        round_
        for round_ in division.rounds
        if round_.status is not RoundStatus.DRAFT
        and (as_of_round is None or round_.number <= as_of_round)
    )


def build_pairing_request(
    tournament: Tournament,
    division: Division,
    round_: Round,
    *,
    strategy: StrategyRef,
    options: PairingOptions,
    seed: int | None,
    as_of_round: int | None = None,
) -> PairingRequest:
    """Project tournament state into a frozen pairing request.

    Ranking-based strategies default ``as_of_round`` to ``round_.number - 1`` so
    round 1 defaults to pre-tournament seeding at round 0. Existing strategies
    preserve their historical current-state projection when ``as_of_round`` is
    omitted. For an explicit positive as-of round, only started/completed rounds
    through that round contribute standings, opponents, orientation counts, and
    last-round opponents; later rounds and every draft round are excluded.
    ``as_of_round = 0`` includes no results or history and ranks players by
    pre-tournament rating (higher first, missing last, equal ratings sharing a
    rank) with all other history fields zero. ``previous_opponents`` is a
    multiset with one entry per prior board meeting.
    """

    if as_of_round is None and strategy.identifier in _RANKING_STRATEGY_IDENTIFIERS:
        as_of_round = round_.number - 1
    effective_as_of = _validate_as_of_round(division, round_, as_of_round)

    included_rounds = _included_rounds(division, effective_as_of)
    if effective_as_of == 0:
        get_profile(tournament.ruleset)
        seeding_ranks = _seeding_ranks(division.players)
        stats_by_player = {
            player.id: _SnapshotStats(rank=seeding_ranks[player.id]) for player in division.players
        }
    else:
        standings = calculate_standings(
            tournament,
            division.id,
            through_round=effective_as_of,
        )
        stats_by_player = {
            row.player_id: _SnapshotStats(
                rank=row.rank,
                points_half_units=row.points_half_units,
                spread=row.spread,
                games=row.games_played,
                wins=row.wins,
                draws=row.draws,
                losses=row.losses,
                byes=row.byes,
                forfeits=row.forfeits,
            )
            for row in standings.rows
        }

    opponents: dict[PlayerId, list[str]] = {player.id: [] for player in division.players}
    first_player_counts: dict[PlayerId, int] = {player.id: 0 for player in division.players}
    second_player_counts: dict[PlayerId, int] = {player.id: 0 for player in division.players}
    last_round_opponents: dict[PlayerId, str | None] = {
        player.id: None for player in division.players
    }

    for started_round in included_rounds:
        for board in started_round.boards:
            player_1, player_2 = board.players
            opponents[player_1].append(str(player_2))
            opponents[player_2].append(str(player_1))
            if board.first_player_id == player_1:
                first_player_counts[player_1] += 1
                second_player_counts[player_2] += 1
            elif board.first_player_id == player_2:
                first_player_counts[player_2] += 1
                second_player_counts[player_1] += 1

    if effective_as_of is not None and effective_as_of > 0:
        as_of = next(round_ for round_ in division.rounds if round_.number == effective_as_of)
        for board in as_of.boards:
            player_1, player_2 = board.players
            last_round_opponents[player_1] = str(player_2)
            last_round_opponents[player_2] = str(player_1)

    players = tuple(
        PairingPlayer(
            player_id=str(player.id),
            display_number=player.display_number,
            eligible=player.status is PlayerStatus.ACTIVE,
            history=PlayerHistory(
                rank=stats_by_player[player.id].rank,
                points_half_units=stats_by_player[player.id].points_half_units,
                spread=stats_by_player[player.id].spread,
                games=stats_by_player[player.id].games,
                wins=stats_by_player[player.id].wins,
                draws=stats_by_player[player.id].draws,
                losses=stats_by_player[player.id].losses,
                byes=stats_by_player[player.id].byes,
                forfeits=stats_by_player[player.id].forfeits,
                previous_opponents=tuple(sorted(opponents[player.id])),
                first_player_count=first_player_counts[player.id],
                second_player_count=second_player_counts[player.id],
                last_round_opponent=last_round_opponents[player.id],
            ),
        )
        for player in division.players
    )
    return PairingRequest(
        ruleset=PairingRulesetRef(tournament.ruleset.identifier, tournament.ruleset.version),
        division_id=str(division.id),
        round_number=round_.number,
        players=players,
        strategy=strategy,
        options=_translate_options(options),
        seed=seed,
        as_of_round=effective_as_of,
    )


def generate_pairing(request: PairingRequest) -> PairingResult:
    """Run the shared dispatcher and independently validate its result."""

    outcome = pairing_api.pair(request)
    if isinstance(outcome, PairingFailure):
        raise PairingError(outcome.diagnostics)
    diagnostics = validate_pairing(request, outcome)
    if diagnostics:
        raise PairingError(diagnostics)
    return outcome


def translate_pairing_result(
    result: PairingResult,
    *,
    division: Division,
    default_bye_spread: int,
) -> tuple[tuple[Board, ...], tuple[StandaloneOutcome, ...]]:
    """Translate opaque pairing identifiers back into domain plan entries.

    Generated byes become standalone byes using the tournament's configured
    default bye spread. Ineligible or unpaired request players are not added.
    """

    player_ids = {str(player.id): player.id for player in division.players}

    def resolve(opaque_id: str, *, role: str, board_number: int | None = None) -> PlayerId:
        player_id = player_ids.get(opaque_id)
        if player_id is None:
            context: dict[str, DiagnosticValue] = {"player_id": opaque_id, "role": role}
            if board_number is not None:
                context["board_number"] = board_number
            raise PairingError(
                (
                    Diagnostic(
                        code=DiagnosticCode.UNKNOWN_PLAYER,
                        message=f"Pairing result references unknown player {opaque_id!r}.",
                        context=context,
                    ),
                )
            )
        return player_id

    boards = tuple(
        Board(
            result_board.number,
            (
                resolve(
                    result_board.players[0],
                    role="board",
                    board_number=result_board.number,
                ),
                resolve(
                    result_board.players[1],
                    role="board",
                    board_number=result_board.number,
                ),
            ),
            first_player_id=resolve(
                result_board.first_player_id,
                role="first_player",
                board_number=result_board.number,
            ),
        )
        for result_board in result.boards
    )
    standalone_outcomes = tuple(
        StandaloneOutcome(
            resolve(bye_id, role="bye"),
            StandaloneOutcomeKind.BYE,
            default_bye_spread,
        )
        for bye_id in result.byes
    )
    return boards, standalone_outcomes


def _translate_options(options: object) -> PairingContractOptions:
    if isinstance(options, ManualOptions):
        return PairingManualOptions(
            boards=tuple(
                PairingManualBoard(
                    players=cast(
                        tuple[str, str],
                        tuple(str(player_id) for player_id in board.players),
                    ),
                    first_player_id=str(board.first_player_id),
                )
                for board in options.boards
            ),
            byes=tuple(str(player_id) for player_id in options.byes),
        )
    if isinstance(
        options,
        (
            SeededRandomOptions,
            RoundRobinOptions,
            KingOfTheHillOptions,
            QueenOfTheHillOptions,
            SwissOptions,
            QuartileOptions,
        ),
    ):
        return options
    expected = tuple(
        sorted(
            {
                MANUAL_STRATEGY.identifier,
                SEEDED_RANDOM_STRATEGY.identifier,
                ROUND_ROBIN_STRATEGY.identifier,
                KING_OF_THE_HILL_STRATEGY.identifier,
                QUEEN_OF_THE_HILL_STRATEGY.identifier,
                SWISS_STRATEGY.identifier,
                QUARTILE_STRATEGY.identifier,
            }
        )
    )
    raise PairingError(
        (
            Diagnostic(
                code=DiagnosticCode.INVALID_STRATEGY_OPTIONS,
                message=(
                    f"Unsupported pairing options type {type(options).__name__!r}; "
                    "use ManualOptions, SeededRandomOptions, RoundRobinOptions, "
                    "KingOfTheHillOptions, QueenOfTheHillOptions, SwissOptions, "
                    "or QuartileOptions."
                ),
                context={
                    "actual_options": type(options).__name__,
                    "supported_strategies": expected,
                },
            ),
        )
    )
