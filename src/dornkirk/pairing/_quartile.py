"""Fixed-group three-round Quartile pairing.

The strategy is pure and deterministic:

* eligible players are ranked with the shared ranking helper (ascending
  ``history.rank`` with seeded equal-rank tie resolution) and split into four
  contiguous quartiles sized ``[k, k, k, k]`` for ``N = 4k``, ``[k, k, k,
  k+1]`` for ``N = 4k+1``, ``[k+1, k+1, k, k]`` for ``N = 4k+2``, and
  ``[k+1, k+1, k+1, k]`` for ``N = 4k+3``;
* quartiles are folded into serpentine rows (Q1 top-down, Q2 bottom-up, Q3
  top-down, Q4 bottom-up), omitting missing positions;
* rows are shaped into final groups: ``r=1`` appends the trailing singleton
  row to the previous row (bottom group of 5), ``r=2`` merges the last two raw
  rows into the bottom group of 6, and ``r=3`` leaves the bottom row of 3 plus
  a BYE;
* each group is sorted internally by rank and receives a fixed three-round
  schedule, with boards numbered sequentially group by group from the top.

Canonical group-of-6 schedule (first three rounds of the standard circle
method for ranked players ``[p0, p1, p2, p3, p4, p5]``, pairs listed in
ascending rank order and sorted by their first player):

* R1: ``(p0, p5), (p1, p4), (p2, p3)``
* R2: ``(p0, p4), (p1, p2), (p3, p5)``
* R3: ``(p0, p3), (p1, p5), (p2, p4)``

Group of 3 + BYE schedule: R1 ``(p0, p2)`` bye p1; R2 ``(p0, p1)`` bye p2;
R3 ``(p1, p2)`` bye p0.

The same snapshot, seed, and block start reproduce identical group membership
for all three rounds; only the schedule index changes with ``round_number``.
Because this package is pure, the application layer enforces roster, seed,
as-of, and persisted-provenance continuity when continuing a block started at
an earlier round; mismatches refuse atomically rather than regrouping.
"""

from dataclasses import dataclass

from dornkirk.pairing._common import (
    build_board,
    eligible_players,
    rank_players,
    require_as_of_round,
    require_seed,
    unpaired_players,
)
from dornkirk.pairing._prng import SplitMix64
from dornkirk.pairing.diagnostics import DiagnosticCode, diagnostic
from dornkirk.pairing.models import (
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    QuartileOptions,
    ResultBoard,
    StrategyRef,
    TraceEvent,
    TraceEventKind,
    trace_event,
)

_MINIMUM_ELIGIBLE_PLAYERS = 8


@dataclass(frozen=True, slots=True)
class _RoundSchedule:
    """One round's games and optional bye for a group, as member indices."""

    pairs: tuple[tuple[int, int], ...]
    bye_index: int | None


# Explicit canonical schedules for groups of 3+BYE, 4, 5, and 6. Members are
# sorted by rank, so index 0 is the highest-seeded member of the group.
_GROUP_SCHEDULES: dict[int, tuple[_RoundSchedule, _RoundSchedule, _RoundSchedule]] = {
    3: (
        _RoundSchedule(((0, 2),), 1),
        _RoundSchedule(((0, 1),), 2),
        _RoundSchedule(((1, 2),), 0),
    ),
    4: (
        _RoundSchedule(((0, 3), (1, 2)), None),
        _RoundSchedule(((0, 2), (1, 3)), None),
        _RoundSchedule(((0, 1), (2, 3)), None),
    ),
    5: (
        _RoundSchedule(((0, 4), (1, 3)), 2),
        _RoundSchedule(((0, 3), (1, 2)), 4),
        _RoundSchedule(((0, 1), (2, 4)), 3),
    ),
    6: (
        _RoundSchedule(((0, 5), (1, 4), (2, 3)), None),
        _RoundSchedule(((0, 4), (1, 2), (3, 5)), None),
        _RoundSchedule(((0, 3), (1, 5), (2, 4)), None),
    ),
}

_SCHEDULE_NAMES: dict[int, str] = {
    3: "group_of_3_plus_bye",
    4: "group_of_4",
    5: "group_of_5",
    6: "group_of_6",
}


def _quartile_sizes(count: int) -> tuple[int, int, int, int]:
    """Return the four contiguous quartile sizes for a field of ``count``."""

    k, remainder = divmod(count, 4)
    if remainder == 0:
        return (k, k, k, k)
    if remainder == 1:
        return (k, k, k, k + 1)
    if remainder == 2:
        return (k + 1, k + 1, k, k)
    return (k + 1, k + 1, k + 1, k)


def _expected_group_sizes(count: int) -> tuple[int, ...]:
    """Return the required top-to-bottom group shape for ``count`` players."""

    k, remainder = divmod(count, 4)
    if remainder == 0:
        return (4,) * k
    if remainder == 1:
        return (4,) * (k - 1) + (5,)
    if remainder == 2:
        return (4,) * (k - 1) + (6,)
    return (4,) * k + (3,)


def _build_groups(
    ranked: tuple[PairingPlayer, ...],
) -> tuple[tuple[PairingPlayer, ...], ...] | None:
    """Split ranked players into serpentine-shape Quartile groups."""

    count = len(ranked)
    sizes = _quartile_sizes(count)
    quartiles: list[tuple[PairingPlayer, ...]] = []
    start = 0
    for size in sizes:
        quartiles.append(ranked[start : start + size])
        start += size

    raw_rows: list[list[PairingPlayer]] = []
    for row_index in range(max(sizes)):
        row: list[PairingPlayer] = []
        for quartile_index, quartile in enumerate(quartiles):
            if row_index >= len(quartile):
                continue
            if quartile_index in (1, 3):
                row.append(quartile[len(quartile) - 1 - row_index])
            else:
                row.append(quartile[row_index])
        raw_rows.append(row)

    _, remainder = divmod(count, 4)
    if remainder == 1:
        trailing = raw_rows.pop()
        if len(trailing) != 1:
            return None
        raw_rows[-1].extend(trailing)
    elif remainder == 2:
        last_row = raw_rows.pop()
        previous_row = raw_rows.pop()
        merged = [*previous_row, *last_row]
        if len(merged) != 6:
            return None
        raw_rows.append(merged)

    rank_index = {player.player_id: index for index, player in enumerate(ranked)}
    groups = tuple(
        tuple(sorted(row, key=lambda player: rank_index[player.player_id])) for row in raw_rows
    )
    if tuple(len(group) for group in groups) != _expected_group_sizes(count):
        return None
    return groups


def pair_quartile(
    request: PairingRequest,
    strategy: StrategyRef,
    options: QuartileOptions,
) -> PairingResult | PairingFailure:
    """Produce a fixed-group Quartile draw or a structured failure."""

    seed_failure = require_seed(request, strategy)
    if seed_failure is not None:
        return seed_failure
    snapshot_failure = require_as_of_round(request, strategy)
    if snapshot_failure is not None:
        return snapshot_failure

    eligible = eligible_players(request)
    if len(eligible) < _MINIMUM_ELIGIBLE_PLAYERS:
        return PairingFailure(
            (
                diagnostic(
                    DiagnosticCode.NO_LEGAL_DRAW,
                    f"Quartile pairing requires at least {_MINIMUM_ELIGIBLE_PLAYERS} "
                    f"eligible players; found {len(eligible)}.",
                    strategy=strategy.identifier,
                    version=strategy.version,
                    division_id=request.division_id,
                    round_number=request.round_number,
                    eligible_player_count=len(eligible),
                    minimum_eligible_player_count=_MINIMUM_ELIGIBLE_PLAYERS,
                    reason="below_minimum_field_size",
                ),
            )
        )

    block_start = (
        options.block_start_round if options.block_start_round is not None else request.round_number
    )
    round_offset = request.round_number - block_start + 1
    if not 1 <= round_offset <= 3:
        return PairingFailure(
            (
                diagnostic(
                    DiagnosticCode.UNSUPPORTED_ROUND_NUMBER,
                    f"Round {request.round_number} is outside the Quartile three-round "
                    f"block starting at round {block_start}.",
                    strategy=strategy.identifier,
                    version=strategy.version,
                    round_number=request.round_number,
                    block_start_round=block_start,
                    block_end_round=block_start + 2,
                    allowed_rounds=tuple(
                        str(round_) for round_ in range(block_start, block_start + 3)
                    ),
                ),
            )
        )

    assert request.seed is not None
    rng = SplitMix64(request.seed)
    ranked, ranking_trace = rank_players(eligible, rng)
    groups = _build_groups(ranked)
    if groups is None:
        return PairingFailure(
            (
                diagnostic(
                    DiagnosticCode.NO_LEGAL_DRAW,
                    "Quartile group construction did not produce the required group shape.",
                    strategy=strategy.identifier,
                    version=strategy.version,
                    division_id=request.division_id,
                    round_number=request.round_number,
                    eligible_player_count=len(ranked),
                    reason="group_shape_mismatch",
                ),
            )
        )

    quartile_sizes = _quartile_sizes(len(ranked))
    trace: list[TraceEvent] = [
        *ranking_trace,
        trace_event(
            TraceEventKind.QUARTILE_BLOCK_SELECTED,
            f"Quartile block starting at round {block_start}: pairing round "
            f"{request.round_number} (round {round_offset} of 3).",
            block_start_round=block_start,
            block_end_round=block_start + 2,
            round_number=request.round_number,
            round_offset=round_offset,
            as_of_round=request.as_of_round,
            seed=request.seed,
        ),
        trace_event(
            TraceEventKind.QUARTILE_CONSTRUCTED,
            f"Split {len(ranked)} eligible player(s) into four quartiles "
            f"{quartile_sizes} and shaped {len(groups)} group(s).",
            eligible_player_count=len(ranked),
            quartile_sizes=tuple(str(size) for size in quartile_sizes),
            group_count=len(groups),
            group_sizes=tuple(str(len(group)) for group in groups),
        ),
    ]
    for group_index, group in enumerate(groups):
        group_size = len(group)
        trace.append(
            trace_event(
                TraceEventKind.QUARTILE_GROUP_FORMED,
                f"Quartile group {group_index + 1} has {group_size} player(s).",
                group_index=group_index,
                group_size=group_size,
                players=tuple(player.player_id for player in group),
                schedule=_SCHEDULE_NAMES[group_size],
            )
        )

    boards: list[ResultBoard] = []
    bye_ids: list[str] = []
    for group_index, group in enumerate(groups):
        group_size = len(group)
        schedule = _GROUP_SCHEDULES[group_size][round_offset - 1]
        bye_index = schedule.bye_index
        bye_player = group[bye_index] if bye_index is not None else None
        trace.append(
            trace_event(
                TraceEventKind.SCHEDULE_SELECTED,
                f"Selected {_SCHEDULE_NAMES[group_size]} round {round_offset} schedule "
                f"for group {group_index + 1}.",
                group_index=group_index,
                group_size=group_size,
                schedule=_SCHEDULE_NAMES[group_size],
                round_offset=round_offset,
                board_count=len(schedule.pairs),
                bye_player_id=bye_player.player_id if bye_player is not None else None,
            )
        )
        for first_index, second_index in schedule.pairs:
            board, events = build_board(
                len(boards) + 1,
                group[first_index],
                group[second_index],
                rng,
            )
            boards.append(board)
            trace.extend(events)
        if bye_player is not None:
            bye_ids.append(bye_player.player_id)
            trace.append(
                trace_event(
                    TraceEventKind.BYE_ASSIGNED,
                    f"Player {bye_player.player_id} receives the group bye in round "
                    f"{round_offset}.",
                    player_id=bye_player.player_id,
                    rank=bye_player.history.rank,
                    byes=bye_player.history.byes,
                    round_offset=round_offset,
                    group_index=group_index,
                    group_size=group_size,
                    eligible_player_count=len(ranked),
                    reason="quartile_fixed_schedule",
                    counts_as_tournament_bye=True,
                )
            )

    assigned_ids: set[str] = set(bye_ids)
    for board in boards:
        assigned_ids.update(board.players)
    return PairingResult(
        boards=tuple(boards),
        byes=tuple(bye_ids),
        unpaired_players=unpaired_players(request, assigned_ids),
        trace=tuple(trace),
    )
