"""Application-facing pairing options and tournament-to-pairing projection."""

from dataclasses import dataclass
from typing import ClassVar, Literal, cast

import dornkirk.pairing as pairing_api
from dornkirk.application.errors import PairingError
from dornkirk.domain import (
    Board,
    Division,
    PlayerId,
    PlayerStatus,
    Round,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
)
from dornkirk.pairing import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    Diagnostic,
    DiagnosticCode,
    DiagnosticValue,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    RoundRobinOptions,
    SeededRandomOptions,
    StrategyRef,
    validate_pairing,
)
from dornkirk.pairing import ManualBoard as PairingManualBoard
from dornkirk.pairing import ManualOptions as PairingManualOptions
from dornkirk.pairing import RulesetRef as PairingRulesetRef
from dornkirk.rules import calculate_standings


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


type PairingOptions = ManualOptions | SeededRandomOptions | RoundRobinOptions

__all__ = [
    "MANUAL_STRATEGY",
    "ROUND_ROBIN_STRATEGY",
    "SEEDED_RANDOM_STRATEGY",
    "Diagnostic",
    "DiagnosticCode",
    "DiagnosticValue",
    "ManualBoard",
    "ManualOptions",
    "PairingOptions",
    "RoundRobinOptions",
    "SeededRandomOptions",
    "StrategyRef",
]


def build_pairing_request(
    tournament: Tournament,
    division: Division,
    round_: Round,
    *,
    strategy: StrategyRef,
    options: PairingOptions,
    seed: int | None,
) -> PairingRequest:
    """Project current tournament state into a frozen pairing request.

    Standings come from the tournament's registered rules profile (WESPA 0.1
    today), and neutral history is derived only from started/completed rounds.
    Every draft round, including the target round and any prior draft plan, is
    excluded from both standings and opponent/bye/forfeit/orientation counts.
    """

    standings = calculate_standings(tournament, division.id)
    rows_by_player = {row.player_id: row for row in standings.rows}
    opponents: dict[PlayerId, set[str]] = {player.id: set() for player in division.players}
    first_player_counts: dict[PlayerId, int] = {player.id: 0 for player in division.players}
    second_player_counts: dict[PlayerId, int] = {player.id: 0 for player in division.players}

    for started_round in division.rounds:
        if started_round.participants is None:
            continue
        for board in started_round.boards:
            player_1, player_2 = board.players
            opponents[player_1].add(str(player_2))
            opponents[player_2].add(str(player_1))
            if board.first_player_id == player_1:
                first_player_counts[player_1] += 1
                second_player_counts[player_2] += 1
            elif board.first_player_id == player_2:
                first_player_counts[player_2] += 1
                second_player_counts[player_1] += 1

    players = tuple(
        PairingPlayer(
            player_id=str(player.id),
            display_number=player.display_number,
            eligible=player.status is PlayerStatus.ACTIVE,
            history=PlayerHistory(
                rank=rows_by_player[player.id].rank,
                points_half_units=rows_by_player[player.id].points_half_units,
                spread=rows_by_player[player.id].spread,
                games=rows_by_player[player.id].games_played,
                wins=rows_by_player[player.id].wins,
                draws=rows_by_player[player.id].draws,
                losses=rows_by_player[player.id].losses,
                byes=rows_by_player[player.id].byes,
                forfeits=rows_by_player[player.id].forfeits,
                previous_opponents=tuple(sorted(opponents[player.id])),
                first_player_count=first_player_counts[player.id],
                second_player_count=second_player_counts[player.id],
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


def _translate_options(
    options: object,
) -> PairingManualOptions | SeededRandomOptions | RoundRobinOptions:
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
    if isinstance(options, (SeededRandomOptions, RoundRobinOptions)):
        return options
    expected = tuple(
        sorted(
            {
                MANUAL_STRATEGY.identifier,
                SEEDED_RANDOM_STRATEGY.identifier,
                ROUND_ROBIN_STRATEGY.identifier,
            }
        )
    )
    raise PairingError(
        (
            Diagnostic(
                code=DiagnosticCode.INVALID_STRATEGY_OPTIONS,
                message=(
                    f"Unsupported pairing options type {type(options).__name__!r}; "
                    "use ManualOptions, SeededRandomOptions, or RoundRobinOptions."
                ),
                context={
                    "actual_options": type(options).__name__,
                    "supported_strategies": expected,
                },
            ),
        )
    )
