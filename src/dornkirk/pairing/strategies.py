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
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Protocol

from dornkirk.pairing._prng import SplitMix64
from dornkirk.pairing.diagnostics import DiagnosticCode, diagnostic
from dornkirk.pairing.models import (
    ManualOptions,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    ResultBoard,
    RoundRobinOptions,
    SeededRandomOptions,
    StrategyRef,
)
from dornkirk.pairing.validation import validate_request, validate_result

MANUAL_STRATEGY = StrategyRef("manual", "1")
SEEDED_RANDOM_STRATEGY = StrategyRef("seeded_random", "1")
ROUND_ROBIN_STRATEGY = StrategyRef("round_robin", "1")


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


_STRATEGIES: Mapping[StrategyRef, PairingStrategy] = MappingProxyType(
    {
        MANUAL_STRATEGY: _ManualStrategy(),
        SEEDED_RANDOM_STRATEGY: _SeededRandomStrategy(),
        ROUND_ROBIN_STRATEGY: _RoundRobinStrategy(),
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
