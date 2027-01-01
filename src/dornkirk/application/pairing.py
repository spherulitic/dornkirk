"""Application-facing pairing options and tournament-to-pairing projection."""

import json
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
    serialize_request,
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
    "prepare_pairing_request_for_round",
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


def _is_integer_not_bool(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True, slots=True)
class _StoredQuartileSnapshot:
    """Parsed block metadata from one persisted canonical Quartile request snapshot."""

    round_number: int
    block_start_round: int
    option_block_start_round: int | None
    as_of_round: int
    seed: int
    ruleset_identifier: str
    ruleset_version: str
    division_id: str
    players: object
    snapshot: dict[str, object]


def _block_error(reason: str, message: str, **context: DiagnosticValue) -> PairingError:
    return PairingError(
        (
            Diagnostic(
                code=DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
                message=message,
                context={"reason": reason, **context},
            ),
        )
    )


def _parse_quartile_provenance(
    round_: Round,
    *,
    expected_block_start: int | None,
    expected_round_number: int | None = None,
    require_continuation_option: bool = False,
) -> _StoredQuartileSnapshot:
    """Validate and parse a persisted Quartile round's canonical provenance snapshot."""

    provenance = round_.pairing_provenance
    round_number = round_.number
    expected_number = round_number if expected_round_number is None else expected_round_number
    if provenance is None:
        raise _block_error(
            "missing_provenance",
            f"Round {round_number} has no pairing provenance for the Quartile block.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    if provenance.strategy_identifier != QUARTILE_STRATEGY.identifier or (
        provenance.strategy_version != QUARTILE_STRATEGY.version
    ):
        raise _block_error(
            "non_quartile_prior_round",
            f"Round {round_number} was not paired by Quartile strategy "
            f"{QUARTILE_STRATEGY.identifier} v{QUARTILE_STRATEGY.version}.",
            round_number=round_number,
            block_start_round=expected_block_start,
            actual_strategy_identifier=provenance.strategy_identifier,
            actual_strategy_version=provenance.strategy_version,
        )
    try:
        loaded = json.loads(provenance.input_snapshot)
    except (json.JSONDecodeError, ValueError) as exc:
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} has an unreadable canonical pairing snapshot: {exc}.",
            round_number=round_number,
            block_start_round=expected_block_start,
        ) from None
    if not isinstance(loaded, dict):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical pairing snapshot is not a JSON object.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    snapshot = cast("dict[str, object]", loaded)

    strategy = snapshot.get("strategy")
    if (
        not isinstance(strategy, dict)
        or strategy.get("identifier") != QUARTILE_STRATEGY.identifier
        or (strategy.get("version") != QUARTILE_STRATEGY.version)
    ):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot does not describe Quartile v1.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )

    raw_round_number = snapshot.get("round_number")
    if not _is_integer_not_bool(raw_round_number) or raw_round_number != expected_number:
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot has an unexpected round number.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )

    options = snapshot.get("options")
    if not isinstance(options, dict) or options.get("kind") != "quartile":
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot does not carry Quartile options.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    raw_option_start = options.get("block_start_round")
    if raw_option_start is None:
        option_block_start: int | None = None
    elif _is_integer_not_bool(raw_option_start) and cast(int, raw_option_start) > 0:
        option_block_start = cast(int, raw_option_start)
    else:
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot has an invalid block_start_round option.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    resolved_block_start = round_number if option_block_start is None else option_block_start
    if resolved_block_start < 1 or not (
        resolved_block_start <= round_number <= resolved_block_start + 2
    ):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} lies outside its recorded Quartile block starting "
            f"at round {resolved_block_start}.",
            round_number=round_number,
            block_start_round=expected_block_start,
            recorded_block_start_round=resolved_block_start,
        )
    if expected_block_start is not None:
        if resolved_block_start != expected_block_start:
            raise _block_error(
                "block_start_mismatch",
                f"Round {round_number} belongs to Quartile block starting at round "
                f"{resolved_block_start}, not {expected_block_start}.",
                round_number=round_number,
                block_start_round=expected_block_start,
                recorded_block_start_round=resolved_block_start,
            )
        if require_continuation_option and option_block_start != expected_block_start:
            raise _block_error(
                "block_start_mismatch",
                f"Continuation round {round_number} must record block_start_round "
                f"{expected_block_start}.",
                round_number=round_number,
                block_start_round=expected_block_start,
                recorded_block_start_round=resolved_block_start,
                recorded_option_block_start_round=option_block_start,
            )

    raw_as_of = snapshot.get("as_of_round")
    if not _is_integer_not_bool(raw_as_of) or cast(int, raw_as_of) < 0:
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot has an invalid as_of_round.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    as_of_round = cast(int, raw_as_of)

    raw_seed = snapshot.get("seed")
    if not _is_integer_not_bool(raw_seed):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot has no integer seed.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    seed = cast(int, raw_seed)
    if provenance.seed != seed:
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} provenance seed does not match its canonical snapshot.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )

    raw_ruleset = snapshot.get("ruleset")
    if not isinstance(raw_ruleset, dict):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot has no ruleset reference.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    ruleset_identifier = raw_ruleset.get("identifier")
    ruleset_version = raw_ruleset.get("version")
    if not isinstance(ruleset_identifier, str) or not isinstance(ruleset_version, str):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot has an invalid ruleset reference.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    if (
        ruleset_identifier != provenance.ruleset.identifier
        or ruleset_version != provenance.ruleset.version
    ):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} provenance ruleset does not match its canonical snapshot.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )

    division_id = snapshot.get("division_id")
    if not isinstance(division_id, str):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot has no division identifier.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )
    players = snapshot.get("players")
    if not isinstance(players, list):
        raise _block_error(
            "invalid_prior_provenance",
            f"Round {round_number} canonical snapshot has no players list.",
            round_number=round_number,
            block_start_round=expected_block_start,
        )

    return _StoredQuartileSnapshot(
        round_number=round_number,
        block_start_round=resolved_block_start,
        option_block_start_round=option_block_start,
        as_of_round=as_of_round,
        seed=seed,
        ruleset_identifier=ruleset_identifier,
        ruleset_version=ruleset_version,
        division_id=division_id,
        players=players,
        snapshot=snapshot,
    )


def _find_round(division: Division, round_number: int) -> Round | None:
    return next((round_ for round_ in division.rounds if round_.number == round_number), None)


def _active_quartile_block(
    division: Division,
    target_round_number: int,
) -> tuple[int, _StoredQuartileSnapshot] | None:
    """Find an unfinished Quartile block whose fixed window contains the target round."""

    candidates: dict[int, _StoredQuartileSnapshot] = {}
    for prior_number in (target_round_number - 2, target_round_number - 1):
        if prior_number < 1:
            continue
        prior_round = _find_round(division, prior_number)
        if prior_round is None:
            continue
        provenance = prior_round.pairing_provenance
        if provenance is None:
            continue
        if provenance.strategy_identifier != QUARTILE_STRATEGY.identifier or (
            provenance.strategy_version != QUARTILE_STRATEGY.version
        ):
            continue
        info = _parse_quartile_provenance(prior_round, expected_block_start=None)
        block_start = info.block_start_round
        if block_start <= target_round_number <= block_start + 2:
            candidates.setdefault(block_start, info)
    if len(candidates) > 1:
        raise _block_error(
            "conflicting_active_blocks",
            f"Round {target_round_number} overlaps conflicting unfinished Quartile blocks "
            f"{tuple(sorted(candidates))}.",
            round_number=target_round_number,
            block_start_round=target_round_number,
        )
    if not candidates:
        return None
    block_start, info = next(iter(candidates.items()))
    return block_start, info


def _round_start_diagnostic(
    round_number: int,
    block_start: int,
    message: str,
) -> PairingError:
    return PairingError(
        (
            Diagnostic(
                code=DiagnosticCode.UNSUPPORTED_ROUND_NUMBER,
                message=message,
                context={
                    "strategy": QUARTILE_STRATEGY.identifier,
                    "version": QUARTILE_STRATEGY.version,
                    "round_number": round_number,
                    "block_start_round": block_start,
                    "block_end_round": block_start + 2,
                    "allowed_rounds": tuple(
                        str(item) for item in range(max(1, block_start), block_start + 3)
                    ),
                },
            ),
        )
    )


def _validate_quartile_continuation(
    tournament: Tournament,
    division: Division,
    target_round: Round,
    *,
    options: QuartileOptions,
    seed: int | None,
    as_of_round: int | None,
    block_start: int,
) -> PairingRequest:
    """Validate block continuity and project the fixed block-start snapshot request."""

    block_round = _find_round(division, block_start)
    if block_round is None:
        raise _block_error(
            "missing_block_start_round",
            f"Quartile block start round {block_start} does not exist in this division.",
            round_number=target_round.number,
            block_start_round=block_start,
        )
    block_info = _parse_quartile_provenance(
        block_round,
        expected_block_start=block_start,
        expected_round_number=block_start,
    )
    if (
        block_info.ruleset_identifier != tournament.ruleset.identifier
        or block_info.ruleset_version != tournament.ruleset.version
    ):
        raise _block_error(
            "ruleset_mismatch",
            f"Quartile block starting at round {block_start} was recorded for ruleset "
            f"{block_info.ruleset_identifier} {block_info.ruleset_version}, but the "
            f"tournament uses {tournament.ruleset.identifier} {tournament.ruleset.version}.",
            round_number=target_round.number,
            block_start_round=block_start,
        )
    if block_info.division_id != str(division.id):
        raise _block_error(
            "division_mismatch",
            f"Quartile block starting at round {block_start} was recorded for division "
            f"{block_info.division_id}, not {division.id}.",
            round_number=target_round.number,
            block_start_round=block_start,
        )

    if seed is None:
        raise PairingError(
            (
                Diagnostic(
                    code=DiagnosticCode.SEED_REQUIRED,
                    message=(
                        f"Strategy {QUARTILE_STRATEGY.identifier!r} requires an explicit "
                        "integer seed."
                    ),
                    context={
                        "strategy": QUARTILE_STRATEGY.identifier,
                        "version": QUARTILE_STRATEGY.version,
                    },
                ),
            )
        )
    if not _is_integer_not_bool(seed):
        raise PairingError(
            (
                Diagnostic(
                    code=DiagnosticCode.INVALID_SEED,
                    message="Seed must be an integer or None.",
                    context={"seed": _diagnostic_value(seed)},
                ),
            )
        )
    if seed != block_info.seed:
        raise _block_error(
            "seed_mismatch",
            f"Quartile continuation seed {seed} does not match block-start seed "
            f"{block_info.seed} for block starting at round {block_start}.",
            round_number=target_round.number,
            block_start_round=block_start,
            expected_seed=block_info.seed,
            actual_seed=seed,
        )

    if as_of_round is not None:
        supplied_as_of = _validate_as_of_round(division, target_round, as_of_round)
        assert supplied_as_of is not None
        if supplied_as_of != block_info.as_of_round:
            raise PairingError(
                (
                    Diagnostic(
                        code=DiagnosticCode.INVALID_AS_OF_ROUND,
                        message=(
                            f"Quartile continuation at round {target_round.number} must use "
                            f"block-start as_of_round {block_info.as_of_round}; got "
                            f"{supplied_as_of}."
                        ),
                        context={
                            "as_of_round": supplied_as_of,
                            "block_start_as_of_round": block_info.as_of_round,
                            "block_start_round": block_start,
                            "round_number": target_round.number,
                            "reason": "block_start_as_of_mismatch",
                        },
                    ),
                )
            )
        effective_as_of = supplied_as_of
    else:
        effective_as_of = block_info.as_of_round
        _validate_as_of_round(division, target_round, effective_as_of)

    for prior_number in range(block_start + 1, target_round.number):
        prior_round = _find_round(division, prior_number)
        if prior_round is None:
            raise _block_error(
                "missing_prior_block_round",
                f"Round {prior_number} is missing between block start round {block_start} "
                f"and continuation round {target_round.number}.",
                round_number=target_round.number,
                block_start_round=block_start,
                missing_round_number=prior_number,
            )
        prior_info = _parse_quartile_provenance(
            prior_round,
            expected_block_start=block_start,
            expected_round_number=prior_number,
            require_continuation_option=True,
        )
        if prior_info.seed != block_info.seed:
            raise _block_error(
                "seed_mismatch",
                f"Round {prior_number} seed does not match block-start seed.",
                round_number=target_round.number,
                block_start_round=block_start,
                prior_round_number=prior_number,
                expected_seed=block_info.seed,
                actual_seed=prior_info.seed,
            )
        if prior_info.as_of_round != block_info.as_of_round:
            raise _block_error(
                "as_of_mismatch",
                f"Round {prior_number} as_of_round does not match block-start as_of_round.",
                round_number=target_round.number,
                block_start_round=block_start,
                prior_round_number=prior_number,
                expected_as_of_round=block_info.as_of_round,
                actual_as_of_round=prior_info.as_of_round,
            )
        if (
            prior_info.ruleset_identifier != block_info.ruleset_identifier
            or prior_info.ruleset_version != block_info.ruleset_version
        ):
            raise _block_error(
                "ruleset_mismatch",
                f"Round {prior_number} ruleset does not match block-start ruleset.",
                round_number=target_round.number,
                block_start_round=block_start,
                prior_round_number=prior_number,
            )
        if prior_info.division_id != block_info.division_id:
            raise _block_error(
                "division_mismatch",
                f"Round {prior_number} division does not match block-start division.",
                round_number=target_round.number,
                block_start_round=block_start,
                prior_round_number=prior_number,
            )
        if prior_info.players != block_info.players:
            raise _block_error(
                "prior_round_snapshot_mismatch",
                f"Round {prior_number} canonical player snapshot does not match the "
                f"block-start snapshot for block starting at round {block_start}.",
                round_number=target_round.number,
                block_start_round=block_start,
                prior_round_number=prior_number,
            )

    request = build_pairing_request(
        tournament,
        division,
        target_round,
        strategy=QUARTILE_STRATEGY,
        options=options,
        seed=seed,
        as_of_round=effective_as_of,
    )
    current_snapshot = cast(
        "dict[str, object]",
        json.loads(serialize_request(request)),
    )
    recorded_snapshot = block_info.snapshot
    mismatched_fields = tuple(
        field_name
        for field_name in ("ruleset", "division_id", "as_of_round", "seed", "players")
        if current_snapshot.get(field_name) != recorded_snapshot.get(field_name)
    )
    if mismatched_fields:
        recorded_players = _players_by_id(recorded_snapshot.get("players"))
        current_players = _players_by_id(current_snapshot.get("players"))
        added = tuple(sorted(set(current_players) - set(recorded_players)))
        removed = tuple(sorted(set(recorded_players) - set(current_players)))
        changed = tuple(
            sorted(
                player_id
                for player_id in set(current_players) & set(recorded_players)
                if current_players[player_id] != recorded_players[player_id]
            )
        )
        if added or removed:
            reason = "roster_membership_mismatch"
        elif changed:
            reason = "player_snapshot_mismatch"
        else:
            reason = "snapshot_mismatch"
        raise _block_error(
            reason,
            f"Cannot continue Quartile block starting at round {block_start}: current "
            "projected snapshot differs from the block-start canonical snapshot; "
            "refusing to regroup.",
            round_number=target_round.number,
            block_start_round=block_start,
            as_of_round=block_info.as_of_round,
            mismatched_fields=mismatched_fields,
            added_players=added,
            removed_players=removed,
            changed_players=changed,
        )
    return request


def _players_by_id(raw_players: object) -> dict[str, object]:
    if not isinstance(raw_players, list):
        return {}
    result: dict[str, object] = {}
    for entry in raw_players:
        if isinstance(entry, dict):
            player_id = entry.get("player_id")
            if isinstance(player_id, str):
                result[player_id] = entry
    return result


def prepare_pairing_request_for_round(
    tournament: Tournament,
    division: Division,
    round_: Round,
    *,
    strategy: StrategyRef,
    options: PairingOptions,
    seed: int | None,
    as_of_round: int | None = None,
) -> PairingRequest:
    """Project one round's pairing request while enforcing Quartile block continuity.

    Fresh Quartile blocks start from the target round using the normal ranking
    default ``as_of_round = round_.number - 1`` (round 1 seeds from round 0).
    Continuation rounds ``s+1``/``s+2`` require an explicit
    ``QuartileOptions(block_start_round=s)``, validate the persisted block-start
    and intermediate-round provenance, project the recorded block-start as-of
    snapshot regardless of intervening results, and refuse any roster/history
    drift without writing. Unfinished blocks cannot be silently restarted or
    switched to another strategy. Other strategies and non-Quartile runs keep
    their existing projection behavior.
    """

    target_number = round_.number
    quartile_request = strategy == QUARTILE_STRATEGY and isinstance(options, QuartileOptions)
    option_start = options.block_start_round if isinstance(options, QuartileOptions) else None
    option_start_valid = option_start is None or (
        _is_integer_not_bool(option_start) and option_start > 0
    )

    if (
        quartile_request
        and option_start_valid
        and option_start is not None
        and (target_number < option_start or target_number > option_start + 2)
    ):
        raise _round_start_diagnostic(
            target_number,
            option_start,
            f"Round {target_number} is outside the Quartile three-round block "
            f"starting at round {option_start} (rounds {option_start}, "
            f"{option_start + 1}, {option_start + 2}).",
        )

    active = _active_quartile_block(division, target_number)
    if active is not None:
        active_start, _active_info = active
        proper_continuation = (
            quartile_request and option_start_valid and option_start == active_start
        )
        if not proper_continuation:
            if strategy.identifier == QUARTILE_STRATEGY.identifier and (
                strategy.version == QUARTILE_STRATEGY.version
            ):
                if option_start is None or option_start == target_number:
                    reason = "unfinished_block_restart"
                    message = (
                        f"Cannot start a fresh Quartile block at round {target_number}: "
                        f"unfinished block starting at round {active_start} is active."
                    )
                else:
                    reason = "block_start_mismatch"
                    message = (
                        f"Cannot pair round {target_number} as Quartile block starting at "
                        f"round {_diagnostic_value(option_start)}: active unfinished block "
                        f"starts at round {active_start}."
                    )
            else:
                reason = "active_block_strategy_switch"
                message = (
                    f"Cannot pair round {target_number} with strategy "
                    f"{strategy.identifier!r}: unfinished Quartile block starting at round "
                    f"{active_start} is active and requires its continuation."
                )
            raise _block_error(
                reason,
                message,
                round_number=target_number,
                block_start_round=active_start,
                block_end_round=active_start + 2,
                requested_strategy=strategy.identifier,
                requested_strategy_version=strategy.version,
                requested_block_start_round=_diagnostic_value(option_start),
            )

    if (
        quartile_request
        and option_start_valid
        and option_start is not None
        and option_start < target_number
    ):
        return _validate_quartile_continuation(
            tournament,
            division,
            round_,
            options=cast(QuartileOptions, options),
            seed=seed,
            as_of_round=as_of_round,
            block_start=option_start,
        )

    return build_pairing_request(
        tournament,
        division,
        round_,
        strategy=strategy,
        options=options,
        seed=seed,
        as_of_round=as_of_round,
    )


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
    round 1 defaults to pre-tournament seeding at round 0; Quartile continuation
    requests with a recorded block start instead reuse that block's recorded
    block-start as-of round when omitted. Existing strategies preserve their
    historical current-state projection when ``as_of_round`` is omitted. For an
    explicit positive as-of round, only started/completed rounds
    through that round contribute standings, opponents, orientation counts, and
    last-round opponents; later rounds and every draft round are excluded.
    ``as_of_round = 0`` includes no results or history and ranks players by
    pre-tournament rating (higher first, missing last, equal ratings sharing a
    rank) with all other history fields zero. ``previous_opponents`` is a
    multiset with one entry per prior board meeting.
    """

    if as_of_round is None and strategy.identifier in _RANKING_STRATEGY_IDENTIFIERS:
        as_of_round = round_.number - 1
        if strategy == QUARTILE_STRATEGY and isinstance(options, QuartileOptions):
            option_start = options.block_start_round
            if (
                option_start is not None
                and _is_integer_not_bool(option_start)
                and option_start > 0
                and option_start < round_.number
            ):
                block_round = next(
                    (
                        candidate
                        for candidate in division.rounds
                        if candidate.number == option_start
                    ),
                    None,
                )
                if block_round is not None and block_round.pairing_provenance is not None:
                    block_info = _parse_quartile_provenance(
                        block_round,
                        expected_block_start=option_start,
                        expected_round_number=option_start,
                    )
                    as_of_round = block_info.as_of_round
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
    fixed_by_player = {
        player.id: player.fixed_board_number
        for player in division.players
        if player.status is PlayerStatus.ACTIVE and player.fixed_board_number is not None
    }
    reserved = set(fixed_by_player.values())
    used_board_numbers = set(reserved)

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

    boards_list: list[Board] = []
    for result_board in result.boards:
        player_1 = resolve(
            result_board.players[0],
            role="board",
            board_number=result_board.number,
        )
        player_2 = resolve(
            result_board.players[1],
            role="board",
            board_number=result_board.number,
        )
        first_player_id = resolve(
            result_board.first_player_id,
            role="first_player",
            board_number=result_board.number,
        )
        board_number = result_board.number
        if fixed_by_player:
            fixed_1 = fixed_by_player.get(player_1)
            fixed_2 = fixed_by_player.get(player_2)
            if fixed_1 is not None and fixed_2 is not None:
                second_player_id = (
                    player_2
                    if first_player_id == player_1
                    else player_1
                    if first_player_id == player_2
                    else player_2
                )
                board_number = fixed_by_player.get(second_player_id, fixed_2)
            elif fixed_1 is not None:
                board_number = fixed_1
            elif fixed_2 is not None:
                board_number = fixed_2
            else:
                board_number = 1
                while board_number in used_board_numbers:
                    board_number += 1
            used_board_numbers.add(board_number)
        boards_list.append(
            Board(
                board_number,
                (player_1, player_2),
                first_player_id=first_player_id,
            )
        )
    boards = tuple(boards_list)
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
