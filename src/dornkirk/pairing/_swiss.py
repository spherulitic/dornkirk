"""Regular WESPA/tsh 3.340-style Swiss pairing.

The implementation is a pure, deterministic port of tsh's regular Swiss
pairing behaviour within the supported scope:

* eligible players are ranked with the shared ranking helper and split into
  score ("win") groups by ``points_half_units`` in descending order;
  byes are expected to be projected as win-equivalent points by the caller,
  and draws (half-point scores) simply fall into their natural score group;
* groups are processed top, bottom, next top, next bottom, and so on;
* an odd group promotes the top player of the next lower group (or, for an
  odd bottom group, floats down the lowest-ranked player of the nearest higher
  group); if a group still cannot be paired within the hard repeat cap, two
  more players are promoted/floated at a time;
* within a group, opponent preference is (1) fewest prior meetings,
  (2) avoid the previous round's opponent, (3) complementary first/second
  balance, (4) closest to half a group away in ranking, (5) ranking order;
* players with the fewest legal candidates are assigned first (ties by
  ranking), with deterministic backtracking;
* if the ordinary group decomposition cannot be completed, pairing falls back
  to merging the remaining groups, and finally the whole division, before
  returning an explicit structured failure.

Repeat history is read from the multiset ``history.previous_opponents`` and
``allowed_repeats = n`` is a hard cap: a pair with ``p`` prior meetings is
legal only when ``p <= n`` (so the pair may meet at most ``n + 1`` times).
No automatic repeat repair is performed.
"""

from collections import Counter
from dataclasses import dataclass

from dornkirk.pairing._common import (
    build_board,
    eligible_players,
    rank_players,
    require_as_of_round,
    require_seed,
    select_bye,
    unpaired_players,
)
from dornkirk.pairing._prng import SplitMix64
from dornkirk.pairing.diagnostics import DiagnosticCode, diagnostic
from dornkirk.pairing.models import (
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    ResultBoard,
    StrategyRef,
    SwissOptions,
    TraceEvent,
    TraceEventKind,
    trace_event,
)


@dataclass(frozen=True, slots=True)
class _SwissGroup:
    """One working score group in ranking order."""

    score: int
    players: tuple[PairingPlayer, ...]


@dataclass(frozen=True, slots=True)
class _GroupPairing:
    """A matched collection of players together with its decision trace."""

    pairs: tuple[tuple[PairingPlayer, PairingPlayer], ...]
    trace: tuple[TraceEvent, ...]


@dataclass(frozen=True, slots=True)
class _SwissContext:
    """Immutable per-request Swiss pairing context."""

    allowed_repeats: int
    rank_index: dict[str, int]
    opponent_counts: dict[str, Counter[str]]

    def prior_meetings(self, player_1: PairingPlayer, player_2: PairingPlayer) -> int:
        """Count prior meetings from both players' multiset histories.

        The larger count is used so asymmetric or partially populated histories
        can never silently undercount prior meetings and exceed the hard cap.
        """

        count_1 = self.opponent_counts[player_1.player_id][player_2.player_id]
        count_2 = self.opponent_counts[player_2.player_id][player_1.player_id]
        return max(count_1, count_2)

    def is_previous_round_opponent(
        self,
        player_1: PairingPlayer,
        player_2: PairingPlayer,
    ) -> bool:
        """Return whether either player records the other as last round's opponent."""

        return (
            player_1.history.last_round_opponent == player_2.player_id
            or player_2.history.last_round_opponent == player_1.player_id
        )

    def legal_pair(self, player_1: PairingPlayer, player_2: PairingPlayer) -> bool:
        """Return whether a pair is legal under the hard repeat cap."""

        return self.prior_meetings(player_1, player_2) <= self.allowed_repeats


def _first_second_sign(player: PairingPlayer) -> int:
    difference = player.history.first_player_count - player.history.second_player_count
    if difference > 0:
        return 1
    if difference < 0:
        return -1
    return 0


def _first_second_penalty(player_1: PairingPlayer, player_2: PairingPlayer) -> int:
    """Mirror tsh's complementary first/second balance preference.

    A lower value is better: opposite imbalances (one due first, one due
    second under the common orientation rule) score 0, one neutral player
    scores 1, and matching imbalances score 2.
    """

    return 2 - abs(_first_second_sign(player_1) - _first_second_sign(player_2))


def _canonical_pair(
    player_1: PairingPlayer,
    player_2: PairingPlayer,
    context: _SwissContext,
) -> tuple[PairingPlayer, PairingPlayer]:
    """Order a pair's players by ranking for stable board presentation."""

    if context.rank_index[player_1.player_id] <= context.rank_index[player_2.player_id]:
        return (player_1, player_2)
    return (player_2, player_1)


def _pair_group_one(
    group: _SwissGroup,
    context: _SwissContext,
) -> tuple[tuple[PairingPlayer, PairingPlayer], ...] | None:
    """Find a legal perfect matching for one even-sized group.

    Opponents are tried in tsh priority order and players with the fewest
    legal candidates are assigned first (ties by ranking). Failed remaining
    sets are memoized because candidate legality and preference are static for
    the round; no partial matching is ever returned.
    """

    players = group.players
    size = len(players)
    if size == 0:
        return ()
    if size % 2 == 1:
        return None

    def priority_key(player_index: int, opponent_index: int) -> tuple[int, ...]:
        player = players[player_index]
        opponent = players[opponent_index]
        meetings = context.prior_meetings(player, opponent)
        previous_round = 1 if context.is_previous_round_opponent(player, opponent) else 0
        need_penalty = _first_second_penalty(player, opponent)
        distance = abs(size - abs(2 * (player_index - opponent_index)))
        return (
            meetings,
            previous_round,
            need_penalty,
            distance,
            context.rank_index[opponent.player_id],
        )

    failed_states: set[tuple[int, ...]] = set()

    def solve(
        remaining: tuple[int, ...],
    ) -> tuple[tuple[int, int], ...] | None:
        if not remaining:
            return ()
        if remaining in failed_states:
            return None

        best_index: int | None = None
        best_count = 0
        best_rank = 0
        for index in remaining:
            player = players[index]
            count = sum(
                1
                for candidate_index in remaining
                if candidate_index != index and context.legal_pair(player, players[candidate_index])
            )
            if count == 0:
                failed_states.add(remaining)
                return None
            rank = context.rank_index[player.player_id]
            if (
                best_index is None
                or count < best_count
                or (count == best_count and rank < best_rank)
            ):
                best_index = index
                best_count = count
                best_rank = rank

        assert best_index is not None
        candidates = [
            candidate_index
            for candidate_index in remaining
            if candidate_index != best_index
            and context.legal_pair(players[best_index], players[candidate_index])
        ]
        candidates.sort(key=lambda candidate_index: priority_key(best_index, candidate_index))
        for candidate_index in candidates:
            rest = tuple(
                index for index in remaining if index != best_index and index != candidate_index
            )
            solution = solve(rest)
            if solution is not None:
                return ((best_index, candidate_index), *solution)

        failed_states.add(remaining)
        return None

    matching = solve(tuple(range(size)))
    if matching is None:
        return None
    return tuple(
        _canonical_pair(players[player_index], players[opponent_index], context)
        for player_index, opponent_index in matching
    )


def _make_score_groups(players: tuple[PairingPlayer, ...]) -> tuple[_SwissGroup, ...]:
    """Group ranked players by descending WESPA score in half-point units."""

    by_score: dict[int, list[PairingPlayer]] = {}
    for player in players:
        by_score.setdefault(player.history.points_half_units, []).append(player)
    return tuple(
        _SwissGroup(score=score, players=tuple(by_score[score]))
        for score in sorted(by_score, reverse=True)
    )


def _sort_players(
    players: list[PairingPlayer] | tuple[PairingPlayer, ...],
    context: _SwissContext,
) -> tuple[PairingPlayer, ...]:
    return tuple(sorted(players, key=lambda player: context.rank_index[player.player_id]))


def _score_group_trace(groups: tuple[_SwissGroup, ...]) -> tuple[TraceEvent, ...]:
    return tuple(
        trace_event(
            TraceEventKind.SCORE_GROUP_FORMED,
            f"Score group {index} ({group.score} half-points) has {len(group.players)} player(s).",
            group_index=index,
            points_half_units=group.score,
            player_count=len(group.players),
            players=tuple(player.player_id for player in group.players),
        )
        for index, group in enumerate(groups)
    )


def _take_top_player(
    groups: list[_SwissGroup],
    *,
    reason: str,
    destination_score: int,
) -> tuple[PairingPlayer, TraceEvent] | None:
    """Remove and return the top-ranked player of the first remaining group."""

    if not groups:
        return None
    source_group = groups[0]
    if not source_group.players:
        return None
    player = source_group.players[0]
    remaining = source_group.players[1:]
    if remaining:
        groups[0] = _SwissGroup(source_group.score, remaining)
    else:
        groups.pop(0)
    event = trace_event(
        TraceEventKind.GROUP_PROMOTION,
        f"Player {player.player_id} promoted from {source_group.score} to "
        f"{destination_score} half-point group ({reason}).",
        player_id=player.player_id,
        from_points_half_units=source_group.score,
        to_points_half_units=destination_score,
        reason=reason,
        remaining_in_source_group=len(remaining),
    )
    return player, event


def _take_bottom_player(
    groups: list[_SwissGroup],
    *,
    reason: str,
    destination_score: int,
) -> tuple[PairingPlayer, TraceEvent] | None:
    """Remove and return the lowest-ranked player of the nearest higher group."""

    if not groups:
        return None
    source_group = groups[-1]
    if not source_group.players:
        return None
    player = source_group.players[-1]
    remaining = source_group.players[:-1]
    if remaining:
        groups[-1] = _SwissGroup(source_group.score, remaining)
    else:
        groups.pop()
    event = trace_event(
        TraceEventKind.GROUP_FLOAT,
        f"Player {player.player_id} floated down from {source_group.score} to "
        f"{destination_score} half-point group ({reason}).",
        player_id=player.player_id,
        from_points_half_units=source_group.score,
        to_points_half_units=destination_score,
        reason=reason,
        remaining_in_source_group=len(remaining),
    )
    return player, event


def _pair_top(
    groups: tuple[_SwissGroup, ...],
    context: _SwissContext,
) -> tuple[_GroupPairing, tuple[_SwissGroup, ...]] | None:
    """Pair the top group, promoting players from lower groups as needed."""

    top_group = groups[0]
    rest = list(groups[1:])
    players = list(top_group.players)
    trace: list[TraceEvent] = []

    if len(players) % 2 == 1:
        taken = _take_top_player(
            rest,
            reason="odd_group",
            destination_score=top_group.score,
        )
        if taken is None:
            return None
        player, event = taken
        players.append(player)
        trace.append(event)
        players_ordered = _sort_players(players, context)
        players = list(players_ordered)

    while True:
        paired = _pair_group_one(_SwissGroup(top_group.score, tuple(players)), context)
        if paired is not None:
            return _GroupPairing(paired, tuple(trace)), tuple(rest)
        if not rest:
            return None
        for _ in range(2):
            taken = _take_top_player(
                rest,
                reason="unpairable_group",
                destination_score=top_group.score,
            )
            if taken is None:
                return None
            player, event = taken
            players.append(player)
            trace.append(event)
        players = list(_sort_players(players, context))


def _pair_bottom(
    groups: tuple[_SwissGroup, ...],
    context: _SwissContext,
) -> tuple[_GroupPairing, tuple[_SwissGroup, ...]] | None:
    """Pair the bottom group, floating players down from higher groups as needed."""

    bottom_group = groups[-1]
    rest = list(groups[:-1])
    players = list(bottom_group.players)
    trace: list[TraceEvent] = []

    if len(players) % 2 == 1:
        taken = _take_bottom_player(
            rest,
            reason="odd_group",
            destination_score=bottom_group.score,
        )
        if taken is None:
            return None
        player, event = taken
        players.append(player)
        trace.append(event)
        players = list(_sort_players(players, context))

    while True:
        paired = _pair_group_one(_SwissGroup(bottom_group.score, tuple(players)), context)
        if paired is not None:
            return _GroupPairing(paired, tuple(trace)), tuple(rest)
        if not rest:
            return None
        for _ in range(2):
            taken = _take_bottom_player(
                rest,
                reason="unpairable_group",
                destination_score=bottom_group.score,
            )
            if taken is None:
                return None
            player, event = taken
            players.append(player)
            trace.append(event)
        players = list(_sort_players(players, context))


def _flatten_groups(
    groups: tuple[_SwissGroup, ...],
    context: _SwissContext,
) -> _SwissGroup:
    players = [player for group in groups for player in group.players]
    return _SwissGroup(
        score=groups[0].score if groups else 0,
        players=_sort_players(players, context),
    )


def _merge_trace_event(
    groups: tuple[_SwissGroup, ...],
    *,
    whole_division: bool,
) -> TraceEvent:
    player_ids = tuple(sorted(player.player_id for group in groups for player in group.players))
    score_groups = tuple(str(group.score) for group in groups)
    if whole_division:
        return trace_event(
            TraceEventKind.WHOLE_DIVISION_FALLBACK,
            f"Falling back to pairing all {len(player_ids)} remaining players as one group.",
            scope="division",
            group_count=len(groups),
            score_groups=score_groups,
            player_count=len(player_ids),
            players=player_ids,
        )
    return trace_event(
        TraceEventKind.SCORE_GROUP_MERGED,
        f"Merging {len(groups)} remaining score groups into one {len(player_ids)}-player group.",
        scope="remaining",
        group_count=len(groups),
        score_groups=score_groups,
        player_count=len(player_ids),
        players=player_ids,
    )


def _whole_division_fallback(
    groups: tuple[_SwissGroup, ...],
    context: _SwissContext,
) -> _GroupPairing | None:
    merged = _flatten_groups(groups, context)
    paired = _pair_group_one(merged, context)
    if paired is None:
        return None
    event = _merge_trace_event(groups, whole_division=True)
    return _GroupPairing(paired, (event,))


def _combine_pairings(*parts: _GroupPairing) -> _GroupPairing:
    pairs: list[tuple[PairingPlayer, PairingPlayer]] = []
    trace: list[TraceEvent] = []
    for part in parts:
        pairs.extend(part.pairs)
        trace.extend(part.trace)
    return _GroupPairing(tuple(pairs), tuple(trace))


def _pair_groups(
    groups: tuple[_SwissGroup, ...],
    context: _SwissContext,
) -> _GroupPairing | None:
    """Recursively pair score groups in tsh's default top/bottom order."""

    if not groups:
        return _GroupPairing((), ())
    if len(groups) == 1:
        paired = _pair_group_one(groups[0], context)
        if paired is None:
            return None
        return _GroupPairing(paired, ())

    top_result = _pair_top(groups, context)
    if top_result is None:
        return None
    top_paired, rest = top_result
    if not rest:
        return top_paired

    if len(rest) == 1:
        rest_paired = _pair_group_one(rest[0], context)
        if rest_paired is not None:
            return _combine_pairings(top_paired, _GroupPairing(rest_paired, ()))
        return _whole_division_fallback(groups, context)

    bottom_result = _pair_bottom(rest, context)
    if bottom_result is None:
        return _whole_division_fallback(groups, context)
    bottom_paired, middle = bottom_result

    if not middle:
        return _combine_pairings(top_paired, bottom_paired)

    middle_paired: _GroupPairing | None
    if len(middle) == 1:
        middle_one = _pair_group_one(middle[0], context)
        middle_paired = _GroupPairing(middle_one, ()) if middle_one is not None else None
    else:
        middle_paired = _pair_groups(middle, context)

    if middle_paired is not None:
        # Present boards in top-to-bottom score-group order while keeping trace
        # events in decision order (top, bottom, then recursive middle).
        return _GroupPairing(
            (*top_paired.pairs, *middle_paired.pairs, *bottom_paired.pairs),
            (*top_paired.trace, *bottom_paired.trace, *middle_paired.trace),
        )

    # Pairing the middle failed: first try merging the remaining groups, then
    # fall back to pairing the entire division as one group.
    merged_trace = _merge_trace_event(tuple(rest), whole_division=False)
    merged_result = _pair_group_one(_flatten_groups(tuple(rest), context), context)
    if merged_result is not None:
        return _combine_pairings(
            top_paired,
            _GroupPairing(merged_result, (merged_trace,)),
        )
    return _whole_division_fallback(groups, context)


def _build_context(
    players: tuple[PairingPlayer, ...],
    allowed_repeats: int,
) -> _SwissContext:
    rank_index = {player.player_id: index for index, player in enumerate(players)}
    opponent_counts = {
        player.player_id: Counter(player.history.previous_opponents) for player in players
    }
    return _SwissContext(
        allowed_repeats=allowed_repeats,
        rank_index=rank_index,
        opponent_counts=opponent_counts,
    )


def pair_swiss(
    request: PairingRequest,
    strategy: StrategyRef,
    options: SwissOptions,
) -> PairingResult | PairingFailure:
    """Produce a regular Swiss draw or a structured failure."""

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
    active = (
        ranked
        if bye_player is None
        else tuple(player for player in ranked if player.player_id != bye_player.player_id)
    )

    if not active:
        assigned_ids = set(bye_ids)
        return PairingResult(
            boards=(),
            byes=bye_ids,
            unpaired_players=unpaired_players(request, assigned_ids),
            trace=(*ranking_trace, *bye_trace),
        )

    groups = _make_score_groups(active)
    group_trace = _score_group_trace(groups)
    context = _build_context(active, options.allowed_repeats)
    paired = _pair_groups(groups, context)
    if paired is None:
        return PairingFailure(
            (
                diagnostic(
                    DiagnosticCode.NO_LEGAL_DRAW,
                    f"No legal Swiss draw exists for division {request.division_id!r} "
                    f"within allowed_repeats={options.allowed_repeats}. Increase "
                    "allowed_repeats or adjust the eligible field.",
                    strategy=strategy.identifier,
                    version=strategy.version,
                    division_id=request.division_id,
                    round_number=request.round_number,
                    eligible_player_count=len(ranked),
                    active_player_count=len(active),
                    allowed_repeats=options.allowed_repeats,
                    max_meetings_per_pair=options.allowed_repeats + 1,
                    suggested_action="increase_allowed_repeats",
                ),
            )
        )

    trace: list[TraceEvent] = [*ranking_trace, *bye_trace, *group_trace, *paired.trace]
    boards: list[ResultBoard] = []
    for number, (player_1, player_2) in enumerate(paired.pairs, start=1):
        meetings = context.prior_meetings(player_1, player_2)
        if meetings > 0:
            trace.append(
                trace_event(
                    TraceEventKind.REPEAT_USED,
                    f"Board {number} pairs {player_1.player_id} with "
                    f"{player_2.player_id} for prior meeting count {meetings} "
                    f"(allowed_repeats={options.allowed_repeats}).",
                    board_number=number,
                    players=(player_1.player_id, player_2.player_id),
                    repeat_count=meetings,
                    allowed_repeats=options.allowed_repeats,
                )
            )
        board, events = build_board(number, player_1, player_2, rng)
        boards.append(board)
        trace.extend(events)

    assigned_ids = set(bye_ids)
    for board in boards:
        assigned_ids.update(board.players)
    return PairingResult(
        boards=tuple(boards),
        byes=bye_ids,
        unpaired_players=unpaired_players(request, assigned_ids),
        trace=tuple(trace),
    )
