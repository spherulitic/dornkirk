"""Shared ranking, bye, orientation, and trace helpers for automatic strategies.

These helpers are intentionally internal to ``dornkirk.pairing`` but reusable by
all ranking-based strategies (KOTH, QOTH, Swiss, and Quartile). They rely only
on the explicit request seed and canonicalized request data; no ambient random
state or hash ordering is consulted.
"""

from dornkirk.pairing._prng import SplitMix64
from dornkirk.pairing.diagnostics import DiagnosticCode, diagnostic
from dornkirk.pairing.models import (
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    ResultBoard,
    StrategyRef,
    TraceEvent,
    TraceEventKind,
    trace_event,
)


def player_sort_key(player: PairingPlayer) -> tuple[int, str]:
    """Return the canonical request-order key for a player."""

    return (player.display_number, player.player_id)


def eligible_players(request: PairingRequest) -> tuple[PairingPlayer, ...]:
    """Return eligible players in canonical input-independent order."""

    return tuple(
        sorted(
            (player for player in request.players if bool(player.eligible)),
            key=player_sort_key,
        )
    )


def unpaired_players(request: PairingRequest, assigned_ids: set[str]) -> tuple[str, ...]:
    """List request players not included in the draw in canonical order."""

    return tuple(
        player.player_id
        for player in sorted(request.players, key=player_sort_key)
        if player.player_id not in assigned_ids
    )


def require_seed(request: PairingRequest, strategy: StrategyRef) -> PairingFailure | None:
    """Return a structured failure when an explicit seed is absent."""

    if request.seed is not None:
        return None
    return PairingFailure(
        (
            diagnostic(
                DiagnosticCode.SEED_REQUIRED,
                f"Strategy {strategy.identifier!r} requires an explicit integer seed.",
                strategy=strategy.identifier,
                version=strategy.version,
            ),
        )
    )


def require_as_of_round(request: PairingRequest, strategy: StrategyRef) -> PairingFailure | None:
    """Return a structured failure when the explicit standings snapshot is absent."""

    if request.as_of_round is not None:
        return None
    return PairingFailure(
        (
            diagnostic(
                DiagnosticCode.AS_OF_ROUND_REQUIRED,
                f"Ranking strategy {strategy.identifier!r} requires an explicit as_of_round "
                "standings snapshot.",
                strategy=strategy.identifier,
                version=strategy.version,
            ),
        )
    )


def rank_players(
    players: tuple[PairingPlayer, ...],
    rng: SplitMix64,
) -> tuple[tuple[PairingPlayer, ...], tuple[TraceEvent, ...]]:
    """Rank players ascending by ``history.rank`` with seeded equal-rank ties.

    Equal-rank groups are first canonicalized by display number and player ID,
    then shuffled with the supplied seeded PRNG. The returned trace records each
    equal-rank tie group and its resolved order.
    """

    ordered = sorted(
        players,
        key=lambda player: (
            player.history.rank,
            player.display_number,
            player.player_id,
        ),
    )
    ranked = list(ordered)
    trace: list[TraceEvent] = []
    start = 0
    while start < len(ranked):
        end = start + 1
        while end < len(ranked) and ranked[end].history.rank == ranked[start].history.rank:
            end += 1
        if end - start > 1:
            group = ranked[start:end]
            canonical_order = tuple(player.player_id for player in group)
            rng.shuffle(group)
            ranked[start:end] = group
            resolved_order = tuple(player.player_id for player in group)
            trace.append(
                trace_event(
                    TraceEventKind.RANKING_TIE,
                    f"Equal-rank group at rank {group[0].history.rank} resolved by seeded shuffle.",
                    rank=group[0].history.rank,
                    players=canonical_order,
                    resolved_order=resolved_order,
                )
            )
        start = end
    return tuple(ranked), tuple(trace)


def select_bye(
    ranked: tuple[PairingPlayer, ...],
) -> tuple[PairingPlayer | None, tuple[TraceEvent, ...]]:
    """Select the worst-ranked eligible player with the fewest prior byes.

    An even field has no bye. ``ranked`` is ordered from strongest to weakest,
    already including seeded equal-rank tie resolution.
    """

    if len(ranked) % 2 == 0:
        return None, ()
    minimum_byes = min(player.history.byes for player in ranked)
    candidates = [player for player in ranked if player.history.byes == minimum_byes]
    bye_player = candidates[-1]
    event = trace_event(
        TraceEventKind.BYE_ASSIGNED,
        f"Player {bye_player.player_id} receives the bye as the lowest-ranked player "
        f"with {minimum_byes} prior bye(s).",
        player_id=bye_player.player_id,
        rank=bye_player.history.rank,
        byes=bye_player.history.byes,
        minimum_byes=minimum_byes,
        candidate_count=len(candidates),
        candidates=tuple(player.player_id for player in candidates),
        eligible_player_count=len(ranked),
    )
    return bye_player, (event,)


def build_board(
    number: int,
    player_1: PairingPlayer,
    player_2: PairingPlayer,
    rng: SplitMix64,
) -> tuple[ResultBoard, tuple[TraceEvent, ...]]:
    """Create one oriented board using the common first-player priority rule."""

    first_1 = player_1.history.first_player_count
    first_2 = player_2.history.first_player_count
    second_1 = player_1.history.second_player_count
    second_2 = player_2.history.second_player_count
    if first_1 < first_2:
        first_player_id = player_1.player_id
        reason = "fewer_firsts"
    elif first_2 < first_1:
        first_player_id = player_2.player_id
        reason = "fewer_firsts"
    elif second_1 > second_2:
        first_player_id = player_1.player_id
        reason = "more_seconds"
    elif second_2 > second_1:
        first_player_id = player_2.player_id
        reason = "more_seconds"
    else:
        first_player_id = player_1.player_id if rng.random_below(2) == 0 else player_2.player_id
        reason = "seeded_random"

    players = (player_1.player_id, player_2.player_id)
    board = ResultBoard(
        number=number,
        players=players,
        first_player_id=first_player_id,
    )
    events = (
        trace_event(
            TraceEventKind.BOARD_PAIRED,
            f"Board {number} pairs {players[0]} with {players[1]}.",
            board_number=number,
            players=players,
        ),
        trace_event(
            TraceEventKind.ORIENTATION_SELECTED,
            f"Board {number} first player is {first_player_id} ({reason}).",
            board_number=number,
            players=players,
            first_player_id=first_player_id,
            reason=reason,
            player_1_first_count=first_1,
            player_2_first_count=first_2,
            player_1_second_count=second_1,
            player_2_second_count=second_2,
        ),
    )
    return board, events
