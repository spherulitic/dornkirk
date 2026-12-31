"""Built-in pairing strategies and the single request dispatch entry point.

Manual pairing numbers supplied boards sequentially from 1 in tuple order.
Seeded random pairing requires an explicit integer seed and uses only the
documented SplitMix64 stream in ``dornkirk.pairing._prng`` (seed reduced modulo
``2**64``), canonicalizing input order before Fisher-Yates shuffling, bye
selection, and board orientation.
Round-robin pairing uses circle scheduling: an even field supports ``n - 1``
rounds, an odd field supports ``n`` rounds with one rotating bye, and a zero
field supports no round and returns an explicit failure. Unsupported round
numbers fail rather than repeating opponents or returning partial draws.
King-of-the-Hill and Queen-of-the-Hill are deterministic ranked strategies:
they require an explicit seed and standings snapshot, apply the shared
fewest-byes bye rule first, ignore repeat history completely, pair by ranked
position (adjacent for KOTH; blocks of four 1v3/2v4 for QOTH with an even
two-player tail paired together), and apply the shared orientation priority
rule with seeded fallback. Both emit structured trace events for equal-rank
ties, byes, boards, and orientation decisions.
Swiss pairing groups eligible players by points in half-point units (draws
count half, byes are win-equivalent in the projected standings), processes
score groups in tsh's default top/bottom order, promotes/floats players from
adjacent groups, falls back to merging remaining groups and finally the whole
division, and enforces ``allowed_repeats`` as a hard cap (n means at most n+1
meetings, never silently exceeded or repaired). Regular Swiss uses the
requested as-of snapshot; Fontes is regular Swiss projected from an explicit
earlier as-of round.
Quartile pairing builds fixed three-round serpentine groups for fields of at
least eight eligible players, applies deterministic group schedules (including
fixed byes in groups of five and three-plus-BYE), supports explicit block
continuation within a three-round window, and uses the same ranking,
orientation, and trace helpers.
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Protocol

from dornkirk.pairing._common import (
    build_board,
    eligible_players,
    rank_players,
    require_as_of_round,
    require_seed,
    select_bye,
)
from dornkirk.pairing._prng import SplitMix64
from dornkirk.pairing._quartile import pair_quartile
from dornkirk.pairing._swiss import pair_swiss
from dornkirk.pairing.diagnostics import DiagnosticCode, diagnostic
from dornkirk.pairing.models import (
    KingOfTheHillOptions,
    ManualOptions,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    QuartileOptions,
    QueenOfTheHillOptions,
    ResultBoard,
    RoundRobinOptions,
    SeededRandomOptions,
    StrategyRef,
    SwissOptions,
    TraceEvent,
)
from dornkirk.pairing.validation import (
    quartile_option_diagnostics,
    swiss_option_diagnostics,
    validate_request,
    validate_result,
)

MANUAL_STRATEGY = StrategyRef("manual", "1")
SEEDED_RANDOM_STRATEGY = StrategyRef("seeded_random", "1")
ROUND_ROBIN_STRATEGY = StrategyRef("round_robin", "1")
KING_OF_THE_HILL_STRATEGY = StrategyRef("king_of_the_hill", "1")
QUEEN_OF_THE_HILL_STRATEGY = StrategyRef("queen_of_the_hill", "1")
SWISS_STRATEGY = StrategyRef("swiss", "1")
QUARTILE_STRATEGY = StrategyRef("quartile", "1")


class PairingStrategy(Protocol):
    """Substitutable pairing strategy boundary."""

    @property
    def strategy(self) -> StrategyRef: ...

    def pair(self, request: PairingRequest) -> PairingResult | PairingFailure: ...


def _player_sort_key(player: PairingPlayer) -> tuple[int, str]:
    return (player.display_number, player.player_id)


def _invalid_options(request: PairingRequest, expected: str) -> PairingFailure:
    actual = type(request.options).__name__
    return PairingFailure(
        (
            diagnostic(
                DiagnosticCode.INVALID_STRATEGY_OPTIONS,
                f"Strategy {request.strategy.identifier!r} expects {expected} options, "
                f"got {actual}.",
                strategy=request.strategy.identifier,
                version=request.strategy.version,
                expected_options=expected,
                actual_options=actual,
            ),
        )
    )


def _unpaired_players(request: PairingRequest, assigned_ids: set[str]) -> tuple[str, ...]:
    return tuple(
        player.player_id
        for player in sorted(request.players, key=_player_sort_key)
        if player.player_id not in assigned_ids
    )


class _ManualStrategy:
    @property
    def strategy(self) -> StrategyRef:
        return MANUAL_STRATEGY

    def pair(self, request: PairingRequest) -> PairingResult | PairingFailure:
        options = request.options
        if not isinstance(options, ManualOptions):
            return _invalid_options(request, "ManualOptions")

        boards = tuple(
            ResultBoard(
                number=index,
                players=manual_board.players,
                first_player_id=manual_board.first_player_id,
            )
            for index, manual_board in enumerate(options.boards, start=1)
        )
        byes = tuple(sorted(options.byes))
        assigned_ids: set[str] = set(byes)
        for manual_board in options.boards:
            assigned_ids.update(manual_board.players)
        return PairingResult(
            boards=boards,
            byes=byes,
            unpaired_players=_unpaired_players(request, assigned_ids),
        )


class _SeededRandomStrategy:
    @property
    def strategy(self) -> StrategyRef:
        return SEEDED_RANDOM_STRATEGY

    def pair(self, request: PairingRequest) -> PairingResult | PairingFailure:
        options = request.options
        if not isinstance(options, SeededRandomOptions):
            return _invalid_options(request, "SeededRandomOptions")
        if request.seed is None:
            return PairingFailure(
                (
                    diagnostic(
                        DiagnosticCode.SEED_REQUIRED,
                        "Seeded random pairing requires an explicit integer seed.",
                        strategy=SEEDED_RANDOM_STRATEGY.identifier,
                        version=SEEDED_RANDOM_STRATEGY.version,
                    ),
                )
            )

        eligible = sorted(
            (player for player in request.players if bool(player.eligible)),
            key=_player_sort_key,
        )
        rng = SplitMix64(request.seed)
        working = list(eligible)
        rng.shuffle(working)

        bye_ids: tuple[str, ...] = ()
        if len(working) % 2 == 1:
            bye_index = rng.random_below(len(working))
            bye_ids = (working.pop(bye_index).player_id,)

        boards: list[ResultBoard] = []
        for index in range(0, len(working), 2):
            player_1 = working[index]
            player_2 = working[index + 1]
            first_player_id = player_1.player_id if rng.random_below(2) == 0 else player_2.player_id
            boards.append(
                ResultBoard(
                    number=len(boards) + 1,
                    players=(player_1.player_id, player_2.player_id),
                    first_player_id=first_player_id,
                )
            )

        assigned_ids = set(bye_ids)
        for board in boards:
            assigned_ids.update(board.players)
        return PairingResult(
            boards=tuple(boards),
            byes=bye_ids,
            unpaired_players=_unpaired_players(request, assigned_ids),
        )


class _RoundRobinStrategy:
    @property
    def strategy(self) -> StrategyRef:
        return ROUND_ROBIN_STRATEGY

    def pair(self, request: PairingRequest) -> PairingResult | PairingFailure:
        options = request.options
        if not isinstance(options, RoundRobinOptions):
            return _invalid_options(request, "RoundRobinOptions")

        eligible = sorted(
            (player for player in request.players if bool(player.eligible)),
            key=_player_sort_key,
        )
        eligible_count = len(eligible)
        max_supported_rounds = (
            0
            if eligible_count == 0
            else eligible_count
            if eligible_count % 2 == 1
            else eligible_count - 1
        )
        if request.round_number > max_supported_rounds:
            return PairingFailure(
                (
                    diagnostic(
                        DiagnosticCode.UNSUPPORTED_ROUND_NUMBER,
                        f"Round-robin pairing supports at most {max_supported_rounds} "
                        f"round(s) for {eligible_count} eligible player(s); round "
                        f"{request.round_number} would repeat opponents or is unavailable.",
                        round_number=request.round_number,
                        max_supported_rounds=max_supported_rounds,
                        eligible_player_count=eligible_count,
                        strategy=ROUND_ROBIN_STRATEGY.identifier,
                    ),
                )
            )

        slots: list[PairingPlayer | None] = list(eligible)
        if eligible_count % 2 == 1:
            slots.append(None)

        rotation = request.round_number - 1
        rotated: list[PairingPlayer | None] = [
            slots[0],
            *slots[1 + rotation :],
            *slots[1 : 1 + rotation],
        ]

        boards: list[ResultBoard] = []
        bye_ids: list[str] = []
        slot_count = len(rotated)
        for index in range(slot_count // 2):
            first_slot = rotated[index]
            second_slot = rotated[slot_count - 1 - index]
            if first_slot is None:
                if second_slot is not None:
                    bye_ids.append(second_slot.player_id)
                continue
            if second_slot is None:
                bye_ids.append(first_slot.player_id)
                continue
            board_index = len(boards)
            first_player_id = (
                first_slot.player_id if (rotation + board_index) % 2 == 0 else second_slot.player_id
            )
            boards.append(
                ResultBoard(
                    number=board_index + 1,
                    players=(first_slot.player_id, second_slot.player_id),
                    first_player_id=first_player_id,
                )
            )

        assigned_ids = set(bye_ids)
        for board in boards:
            assigned_ids.update(board.players)
        return PairingResult(
            boards=tuple(boards),
            byes=tuple(bye_ids),
            unpaired_players=_unpaired_players(request, assigned_ids),
        )


def _koth_pairs(
    ranked: tuple[PairingPlayer, ...],
) -> tuple[tuple[PairingPlayer, PairingPlayer], ...]:
    return tuple((ranked[index], ranked[index + 1]) for index in range(0, len(ranked), 2))


def _qoth_pairs(
    ranked: tuple[PairingPlayer, ...],
) -> tuple[tuple[PairingPlayer, PairingPlayer], ...]:
    pairs: list[tuple[PairingPlayer, PairingPlayer]] = []
    index = 0
    while index + 4 <= len(ranked):
        pairs.append((ranked[index], ranked[index + 2]))
        pairs.append((ranked[index + 1], ranked[index + 3]))
        index += 4
    if index + 2 <= len(ranked):
        pairs.append((ranked[index], ranked[index + 1]))
    return tuple(pairs)


def _pair_ranked(
    request: PairingRequest,
    strategy: StrategyRef,
    pair_remaining: Callable[
        [tuple[PairingPlayer, ...]],
        tuple[tuple[PairingPlayer, PairingPlayer], ...],
    ],
) -> PairingResult | PairingFailure:
    seed_failure = require_seed(request, strategy)
    if seed_failure is not None:
        return seed_failure
    snapshot_failure = require_as_of_round(request, strategy)
    if snapshot_failure is not None:
        return snapshot_failure
    assert request.seed is not None

    rng = SplitMix64(request.seed)
    ranked, ranking_trace = rank_players(eligible_players(request), rng)
    bye_player, bye_trace = select_bye(ranked)
    bye_ids = (bye_player.player_id,) if bye_player is not None else ()
    remaining = (
        ranked
        if bye_player is None
        else tuple(player for player in ranked if player.player_id != bye_player.player_id)
    )
    pairs = pair_remaining(remaining)

    boards: list[ResultBoard] = []
    trace: list[TraceEvent] = [*ranking_trace, *bye_trace]
    for index, (player_1, player_2) in enumerate(pairs, start=1):
        board, events = build_board(index, player_1, player_2, rng)
        boards.append(board)
        trace.extend(events)

    assigned_ids: set[str] = set(bye_ids)
    for board in boards:
        assigned_ids.update(board.players)
    return PairingResult(
        boards=tuple(boards),
        byes=bye_ids,
        unpaired_players=_unpaired_players(request, assigned_ids),
        trace=tuple(trace),
    )


class _KingOfTheHillStrategy:
    @property
    def strategy(self) -> StrategyRef:
        return KING_OF_THE_HILL_STRATEGY

    def pair(self, request: PairingRequest) -> PairingResult | PairingFailure:
        if not isinstance(request.options, KingOfTheHillOptions):
            return _invalid_options(request, "KingOfTheHillOptions")
        return _pair_ranked(request, self.strategy, _koth_pairs)


class _QueenOfTheHillStrategy:
    @property
    def strategy(self) -> StrategyRef:
        return QUEEN_OF_THE_HILL_STRATEGY

    def pair(self, request: PairingRequest) -> PairingResult | PairingFailure:
        if not isinstance(request.options, QueenOfTheHillOptions):
            return _invalid_options(request, "QueenOfTheHillOptions")
        return _pair_ranked(request, self.strategy, _qoth_pairs)


class _SwissStrategy:
    @property
    def strategy(self) -> StrategyRef:
        return SWISS_STRATEGY

    def pair(self, request: PairingRequest) -> PairingResult | PairingFailure:
        options = request.options
        if not isinstance(options, SwissOptions):
            return _invalid_options(request, "SwissOptions")
        option_diagnostics = swiss_option_diagnostics(request, options)
        if option_diagnostics:
            return PairingFailure(option_diagnostics)
        return pair_swiss(request, self.strategy, options)


class _QuartileStrategy:
    @property
    def strategy(self) -> StrategyRef:
        return QUARTILE_STRATEGY

    def pair(self, request: PairingRequest) -> PairingResult | PairingFailure:
        options = request.options
        if not isinstance(options, QuartileOptions):
            return _invalid_options(request, "QuartileOptions")
        option_diagnostics = quartile_option_diagnostics(request, options)
        if option_diagnostics:
            return PairingFailure(option_diagnostics)
        return pair_quartile(request, self.strategy, options)


_STRATEGIES: Mapping[StrategyRef, PairingStrategy] = MappingProxyType(
    {
        MANUAL_STRATEGY: _ManualStrategy(),
        SEEDED_RANDOM_STRATEGY: _SeededRandomStrategy(),
        ROUND_ROBIN_STRATEGY: _RoundRobinStrategy(),
        KING_OF_THE_HILL_STRATEGY: _KingOfTheHillStrategy(),
        QUEEN_OF_THE_HILL_STRATEGY: _QueenOfTheHillStrategy(),
        SWISS_STRATEGY: _SwissStrategy(),
        QUARTILE_STRATEGY: _QuartileStrategy(),
    }
)


def registered_strategies() -> tuple[StrategyRef, ...]:
    """Return the sorted registered strategy identifiers and versions."""

    return tuple(sorted(_STRATEGIES, key=lambda ref: (ref.identifier, ref.version)))


def _resolve_strategy(ref: StrategyRef) -> PairingStrategy | PairingFailure:
    strategy = _STRATEGIES.get(ref)
    if strategy is not None:
        return strategy

    if not any(registered.identifier == ref.identifier for registered in _STRATEGIES):
        supported_identifiers = tuple(sorted({registered.identifier for registered in _STRATEGIES}))
        return PairingFailure(
            (
                diagnostic(
                    DiagnosticCode.UNSUPPORTED_STRATEGY,
                    f"Unknown pairing strategy {ref.identifier!r}. Supported strategies: "
                    f"{', '.join(supported_identifiers)}.",
                    strategy=ref.identifier,
                    version=ref.version,
                    supported_strategies=supported_identifiers,
                ),
            )
        )

    supported_versions = tuple(
        sorted(
            registered.version
            for registered in _STRATEGIES
            if registered.identifier == ref.identifier
        )
    )
    return PairingFailure(
        (
            diagnostic(
                DiagnosticCode.UNSUPPORTED_STRATEGY_VERSION,
                f"Unsupported version {ref.version!r} for pairing strategy "
                f"{ref.identifier!r}. Supported versions: {', '.join(supported_versions)}.",
                strategy=ref.identifier,
                version=ref.version,
                supported_versions=supported_versions,
            ),
        )
    )


def pair(request: PairingRequest) -> PairingResult | PairingFailure:
    """Validate a request, dispatch its strategy, and validate the result.

    This is the single call site for all built-in strategies. It always returns
    either a complete validated ``PairingResult`` or an explicit
    ``PairingFailure`` carrying structured diagnostics; it never returns a
    partial draw.
    """

    request_diagnostics = validate_request(request)
    if request_diagnostics:
        return PairingFailure(request_diagnostics)

    strategy = _resolve_strategy(request.strategy)
    if isinstance(strategy, PairingFailure):
        return strategy

    outcome = strategy.pair(request)
    if isinstance(outcome, PairingFailure):
        return outcome

    result_diagnostics = validate_result(request, outcome)
    if result_diagnostics:
        return PairingFailure(result_diagnostics)
    return outcome
