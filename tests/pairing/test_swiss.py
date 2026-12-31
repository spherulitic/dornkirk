import json
from typing import cast

import dornkirk.pairing as pairing
from dornkirk.pairing import (
    KING_OF_THE_HILL_STRATEGY,
    MANUAL_STRATEGY,
    SWISS_STRATEGY,
    DiagnosticCode,
    KingOfTheHillOptions,
    ManualOptions,
    PairingFailure,
    PairingOptions,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    RulesetRef,
    StrategyRef,
    SwissOptions,
    TraceEventKind,
    pair,
    registered_strategies,
    serialize_request,
    serialize_trace,
    validate_pairing,
    validate_request,
)


def _player(
    player_id: str,
    display_number: int,
    *,
    rank: int | None = None,
    score: int = 0,
    eligible: bool = True,
    byes: int = 0,
    draws: int = 0,
    firsts: int = 0,
    seconds: int = 0,
    previous_opponents: tuple[str, ...] = (),
    last_round_opponent: str | None = None,
) -> PairingPlayer:
    return PairingPlayer(
        player_id=player_id,
        display_number=display_number,
        eligible=eligible,
        history=PlayerHistory(
            rank=display_number if rank is None else rank,
            points_half_units=score,
            draws=draws,
            byes=byes,
            first_player_count=firsts,
            second_player_count=seconds,
            previous_opponents=previous_opponents,
            last_round_opponent=last_round_opponent,
        ),
    )


def _players(count: int, *, score: int = 0) -> tuple[PairingPlayer, ...]:
    return tuple(_player(f"p{index}", index, score=score) for index in range(1, count + 1))


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    allowed_repeats: int = 0,
    options: PairingOptions | None = None,
    strategy: StrategyRef = SWISS_STRATEGY,
    seed: int | None = 2026,
    as_of_round: int | None = 0,
) -> PairingRequest:
    if options is None:
        options = SwissOptions(allowed_repeats=allowed_repeats)
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=2,
        players=players,
        strategy=strategy,
        options=options,
        seed=seed,
        as_of_round=as_of_round,
    )


def _result(request: PairingRequest) -> PairingResult:
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    assert validate_pairing(request, outcome) == ()
    return outcome


def _failure(request: PairingRequest) -> PairingFailure:
    outcome = pair(request)
    assert isinstance(outcome, PairingFailure)
    return outcome


def _board_pairs(result: PairingResult) -> list[tuple[str, str]]:
    return [board.players for board in result.boards]


def test_swiss_basic_score_groups_pair_top_half_with_bottom_half() -> None:
    request = _request(_players(8))
    result = _result(request)
    assert result.boards and [board.number for board in result.boards] == [1, 2, 3, 4]
    assert _board_pairs(result) == [
        ("p1", "p5"),
        ("p2", "p6"),
        ("p3", "p7"),
        ("p4", "p8"),
    ]
    assert result.byes == ()
    assert result.unpaired_players == ()
    assert (
        len([event for event in result.trace if event.kind is TraceEventKind.ORIENTATION_SELECTED])
        == 4
    )
    group_event = next(
        event for event in result.trace if event.kind is TraceEventKind.SCORE_GROUP_FORMED
    )
    assert group_event.context["group_index"] == 0
    assert group_event.context["points_half_units"] == 0
    assert group_event.context["player_count"] == 8
    assert group_event.context["players"] == tuple(f"p{index}" for index in range(1, 9))


def test_swiss_multiple_score_groups_pair_and_number_top_to_bottom() -> None:
    players = tuple(
        _player(f"p{index}", index, score=4 if index <= 4 else 0) for index in range(1, 9)
    )
    result = _result(_request(players))
    assert _board_pairs(result) == [
        ("p1", "p3"),
        ("p2", "p4"),
        ("p5", "p7"),
        ("p6", "p8"),
    ]
    group_events = [
        event for event in result.trace if event.kind is TraceEventKind.SCORE_GROUP_FORMED
    ]
    assert [event.context["points_half_units"] for event in group_events] == [4, 0]
    assert [event.context["players"] for event in group_events] == [
        ("p1", "p2", "p3", "p4"),
        ("p5", "p6", "p7", "p8"),
    ]


def test_swiss_groups_by_points_half_units_including_draws_and_byes() -> None:
    # WESPA draws contribute one half-point unit and a bye is projected as a win,
    # so players are grouped strictly by points_half_units, including odd scores.
    players = (
        _player("p1", 1, score=3, draws=1),
        _player("p2", 2, score=3, draws=1),
        _player("p3", 3, score=3, draws=1),
        _player("p4", 4, score=3, draws=1),
        _player("p5", 5, score=2, byes=1),
        _player("p6", 6, score=2),
        _player("p7", 7, score=1, draws=1),
        _player("p8", 8, score=1, draws=1),
    )
    result = _result(_request(players))
    group_events = [
        event for event in result.trace if event.kind is TraceEventKind.SCORE_GROUP_FORMED
    ]
    assert [event.context["points_half_units"] for event in group_events] == [3, 2, 1]
    assert [event.context["players"] for event in group_events] == [
        ("p1", "p2", "p3", "p4"),
        ("p5", "p6"),
        ("p7", "p8"),
    ]
    assert _board_pairs(result) == [
        ("p1", "p3"),
        ("p2", "p4"),
        ("p5", "p6"),
        ("p7", "p8"),
    ]


def test_swiss_orders_within_group_by_history_rank_not_display_or_input_order() -> None:
    players = (
        _player("p1", 1, rank=4, score=2),
        _player("p2", 2, rank=1, score=2),
        _player("p3", 3, rank=3, score=2),
        _player("p4", 4, rank=2, score=2),
    )
    reordered = (players[3], players[1], players[0], players[2])
    first = _result(_request(players, seed=11))
    second = _result(_request(reordered, seed=11))
    assert first == second
    assert _board_pairs(first) == [("p2", "p3"), ("p4", "p1")]


def test_swiss_default_group_processing_is_top_bottom_then_middle() -> None:
    players = (
        _player("p1", 1, score=6),
        _player("p2", 2, score=6),
        _player("p3", 3, score=6),
        _player("p4", 4, score=4),
        _player("p5", 5, score=4),
        _player("p6", 6, score=2),
        _player("p7", 7, score=2),
        _player("p8", 8, score=0),
    )
    result = _result(_request(players))
    assert _board_pairs(result) == [
        ("p1", "p3"),
        ("p2", "p4"),
        ("p5", "p6"),
        ("p7", "p8"),
    ]
    decision_events = [
        (event.kind, event.context.get("player_id"), event.context.get("reason"))
        for event in result.trace
        if event.kind in {TraceEventKind.GROUP_PROMOTION, TraceEventKind.GROUP_FLOAT}
    ]
    assert decision_events == [
        (TraceEventKind.GROUP_PROMOTION, "p4", "odd_group"),
        (TraceEventKind.GROUP_FLOAT, "p7", "odd_group"),
        (TraceEventKind.GROUP_PROMOTION, "p6", "odd_group"),
    ]


def test_swiss_repeat_cap_zero_refuses_and_raising_it_explicitly_enables_draw() -> None:
    players = (
        _player("p1", 1, previous_opponents=("p2",)),
        _player("p2", 2, previous_opponents=("p1",)),
    )
    refused = _failure(_request(players, allowed_repeats=0))
    assert refused.diagnostics
    diagnostic = refused.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.NO_LEGAL_DRAW
    assert diagnostic.context["strategy"] == "swiss"
    assert diagnostic.context["version"] == "1"
    assert diagnostic.context["allowed_repeats"] == 0
    assert diagnostic.context["max_meetings_per_pair"] == 1
    assert diagnostic.context["suggested_action"] == "increase_allowed_repeats"
    assert "increase allowed_repeats" in diagnostic.message.lower()

    enabled = _result(_request(players, allowed_repeats=1))
    assert _board_pairs(enabled) == [("p1", "p2")]
    repeat_event = next(
        event for event in enabled.trace if event.kind is TraceEventKind.REPEAT_USED
    )
    assert repeat_event.context["board_number"] == 1
    assert repeat_event.context["players"] == ("p1", "p2")
    assert repeat_event.context["repeat_count"] == 1
    assert repeat_event.context["allowed_repeats"] == 1


def test_swiss_repeat_cap_counts_duplicate_previous_opponents_as_multiset() -> None:
    players = (
        _player("p1", 1, previous_opponents=("p2", "p2")),
        _player("p2", 2, previous_opponents=("p1", "p1")),
    )
    refused = _failure(_request(players, allowed_repeats=1))
    assert refused.diagnostics[0].code is DiagnosticCode.NO_LEGAL_DRAW
    assert refused.diagnostics[0].context["allowed_repeats"] == 1

    enabled = _result(_request(players, allowed_repeats=2))
    assert _board_pairs(enabled) == [("p1", "p2")]
    repeat_event = next(
        event for event in enabled.trace if event.kind is TraceEventKind.REPEAT_USED
    )
    assert repeat_event.context["repeat_count"] == 2
    assert repeat_event.context["allowed_repeats"] == 2


def test_swiss_repeat_count_uses_conservative_count_from_asymmetric_history() -> None:
    players = (
        _player("p1", 1, previous_opponents=("p2", "p2")),
        _player("p2", 2),
    )
    refused = _failure(_request(players, allowed_repeats=1))
    assert refused.diagnostics[0].code is DiagnosticCode.NO_LEGAL_DRAW
    result = _result(_request(players, allowed_repeats=2))
    assert _board_pairs(result) == [("p1", "p2")]


def test_swiss_repeat_cap_forces_legal_alternative_and_never_exceeds_cap() -> None:
    players = (
        _player("p1", 1, previous_opponents=("p3",)),
        _player("p2", 2),
        _player("p3", 3, previous_opponents=("p1",)),
        _player("p4", 4),
    )
    result = _result(_request(players, allowed_repeats=0))
    # Ideal half-group opponent p3 is blocked by the hard repeat cap; p2 and p4
    # are equal distance, so ranking picks p2.
    assert _board_pairs(result) == [("p1", "p2"), ("p3", "p4")]
    assert not any(event.kind is TraceEventKind.REPEAT_USED for event in result.trace)


def test_swiss_opponent_priority_minimizes_repeats_before_distance() -> None:
    players = (
        _player("p1", 1, previous_opponents=("p3",)),
        _player("p2", 2),
        _player("p3", 3, previous_opponents=("p1",)),
        _player("p4", 4),
    )
    result = _result(_request(players, allowed_repeats=1))
    # p3 is legal under cap 1 and ideal by distance, but has a repeat while p2
    # and p4 do not; repeat minimization wins.
    assert _board_pairs(result) == [("p1", "p2"), ("p3", "p4")]


def test_swiss_opponent_priority_avoids_last_round_opponent_before_distance() -> None:
    base = [
        _player("p1", 1, previous_opponents=("p2", "p3", "p4"), last_round_opponent="p3"),
        _player("p2", 2, previous_opponents=("p1", "p3", "p4")),
        _player("p3", 3, previous_opponents=("p1", "p2", "p4"), last_round_opponent="p1"),
        _player("p4", 4, previous_opponents=("p1", "p2", "p3")),
    ]
    result = _result(_request(tuple(base), allowed_repeats=1))
    assert _board_pairs(result) == [("p1", "p2"), ("p3", "p4")]
    assert len([event for event in result.trace if event.kind is TraceEventKind.REPEAT_USED]) == 2

    # A last-round marker on either side is enough to avoid the rematch.
    one_sided = [
        _player("p1", 1, previous_opponents=("p2", "p3", "p4")),
        _player("p2", 2, previous_opponents=("p1", "p3", "p4")),
        _player("p3", 3, previous_opponents=("p1", "p2", "p4"), last_round_opponent="p1"),
        _player("p4", 4, previous_opponents=("p1", "p2", "p3"), last_round_opponent="p2"),
    ]
    one_sided_result = _result(_request(tuple(one_sided), allowed_repeats=1))
    assert _board_pairs(one_sided_result) == [("p1", "p2"), ("p3", "p4")]


def test_swiss_opponent_priority_balances_first_second_needs_before_distance() -> None:
    players = (
        _player("p1", 1, firsts=3, seconds=1),
        _player("p2", 2, firsts=1, seconds=3),
        _player("p3", 3, firsts=3, seconds=1),
        _player("p4", 4, firsts=3, seconds=1),
    )
    result = _result(_request(players, seed=5))
    # p3 is ideal by distance but has the same first/second imbalance as p1;
    # p2 has the complementary imbalance, so p1 plays p2.
    assert _board_pairs(result) == [("p1", "p2"), ("p3", "p4")]
    assert result.boards[0].first_player_id == "p2"
    orientation = next(
        event for event in result.trace if event.kind is TraceEventKind.ORIENTATION_SELECTED
    )
    assert orientation.context["reason"] == "fewer_firsts"
    assert orientation.context["first_player_id"] == "p2"


def test_swiss_orientation_uses_common_more_seconds_rule_on_every_board() -> None:
    players = (
        _player("p1", 1, firsts=1, seconds=0),
        _player("p2", 2, firsts=1, seconds=2),
        _player("p3", 3, firsts=2, seconds=0),
        _player("p4", 4, firsts=2, seconds=1),
    )
    result = _result(_request(players, seed=7))
    assert _board_pairs(result) == [("p1", "p2"), ("p3", "p4")]
    assert result.boards[0].first_player_id == "p2"
    assert result.boards[1].first_player_id == "p4"
    orientation_events = [
        event for event in result.trace if event.kind is TraceEventKind.ORIENTATION_SELECTED
    ]
    assert [event.context["reason"] for event in orientation_events] == [
        "more_seconds",
        "more_seconds",
    ]


def test_swiss_odd_win_group_promotes_top_player_of_next_lower_group() -> None:
    players = tuple(_player(f"p{i}", i, score=4 if i <= 3 else 2) for i in range(1, 7))
    result = _result(_request(players))
    assert _board_pairs(result) == [("p1", "p3"), ("p2", "p4"), ("p5", "p6")]
    promotions = [event for event in result.trace if event.kind is TraceEventKind.GROUP_PROMOTION]
    assert len(promotions) == 1
    promotion = promotions[0]
    assert promotion.context["player_id"] == "p4"
    assert promotion.context["from_points_half_units"] == 2
    assert promotion.context["to_points_half_units"] == 4
    assert promotion.context["reason"] == "odd_group"
    assert promotion.context["remaining_in_source_group"] == 2


def test_swiss_unpairable_group_promotes_two_more_players() -> None:
    players = (
        _player("p1", 1, score=4, previous_opponents=("p2",)),
        _player("p2", 2, score=4, previous_opponents=("p1",)),
        _player("p3", 3, score=2),
        _player("p4", 4, score=2),
        _player("p5", 5, score=2),
        _player("p6", 6, score=2),
    )
    result = _result(_request(players, allowed_repeats=0))
    assert _board_pairs(result) == [("p1", "p3"), ("p2", "p4"), ("p5", "p6")]
    promotions = [event for event in result.trace if event.kind is TraceEventKind.GROUP_PROMOTION]
    assert [event.context["player_id"] for event in promotions] == ["p3", "p4"]
    assert [event.context["reason"] for event in promotions] == [
        "unpairable_group",
        "unpairable_group",
    ]


def test_swiss_odd_bottom_group_floats_down_lowest_ranked_higher_player() -> None:
    players = (
        _player("p1", 1, score=4),
        _player("p2", 2, score=4),
        _player("p3", 3, score=2),
        _player("p4", 4, score=2),
        _player("p5", 5, score=2),
        _player("p6", 6, score=0),
        _player("p7", 7, score=0),
        _player("p8", 8, score=0),
    )
    result = _result(_request(players))
    assert _board_pairs(result) == [
        ("p1", "p2"),
        ("p3", "p4"),
        ("p5", "p7"),
        ("p6", "p8"),
    ]
    floats = [event for event in result.trace if event.kind is TraceEventKind.GROUP_FLOAT]
    assert len(floats) == 1
    assert floats[0].context["player_id"] == "p5"
    assert floats[0].context["from_points_half_units"] == 2
    assert floats[0].context["to_points_half_units"] == 0
    assert floats[0].context["reason"] == "odd_group"


def test_swiss_whole_division_fallback_pairs_everyone_and_emits_trace() -> None:
    players = (
        _player("p1", 1, score=4),
        _player("p2", 2, score=4),
        _player("p3", 3, score=2, previous_opponents=("p4",)),
        _player("p4", 4, score=2, previous_opponents=("p3",)),
    )
    result = _result(_request(players, allowed_repeats=0))
    assert _board_pairs(result) == [("p1", "p3"), ("p2", "p4")]
    fallbacks = [
        event for event in result.trace if event.kind is TraceEventKind.WHOLE_DIVISION_FALLBACK
    ]
    assert len(fallbacks) == 1
    assert fallbacks[0].context["scope"] == "division"
    assert fallbacks[0].context["group_count"] == 2
    assert fallbacks[0].context["score_groups"] == ("4", "2")
    assert fallbacks[0].context["player_count"] == 4
    assert fallbacks[0].context["players"] == ("p1", "p2", "p3", "p4")


def test_swiss_middle_fallback_merges_remaining_groups_before_whole_division() -> None:
    players = (
        _player("p1", 1, score=4),
        _player("p2", 2, score=4),
        _player("p3", 3, score=2, previous_opponents=("p4",)),
        _player("p4", 4, score=2, previous_opponents=("p3",)),
        _player("p5", 5, score=0),
        _player("p6", 6, score=0),
    )
    result = _result(_request(players, allowed_repeats=0))
    assert _board_pairs(result) == [("p1", "p2"), ("p3", "p5"), ("p4", "p6")]
    merged = [event for event in result.trace if event.kind is TraceEventKind.SCORE_GROUP_MERGED]
    assert len(merged) == 1
    assert merged[0].context["scope"] == "remaining"
    assert merged[0].context["score_groups"] == ("2", "0")
    assert not any(event.kind is TraceEventKind.WHOLE_DIVISION_FALLBACK for event in result.trace)


def test_swiss_refusal_returns_no_partial_draw_when_no_legal_draw_exists() -> None:
    players = (
        _player("p1", 1, previous_opponents=("p2", "p3", "p4")),
        _player("p2", 2, previous_opponents=("p1",)),
        _player("p3", 3, previous_opponents=("p1",)),
        _player("p4", 4, previous_opponents=("p1",)),
    )
    failed = _failure(_request(players, allowed_repeats=0))
    assert len(failed.diagnostics) == 1
    diagnostic = failed.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.NO_LEGAL_DRAW
    assert diagnostic.context["allowed_repeats"] == 0
    assert diagnostic.context["active_player_count"] == 4
    assert "increase allowed_repeats" in diagnostic.message.lower()


def test_swiss_odd_field_assigns_bye_before_pairing_fewest_byes_worst_rank() -> None:
    players = (
        _player("p1", 1),
        _player("p2", 2),
        _player("p3", 3),
        _player("p4", 4),
        _player("p5", 5, byes=1),
        _player("x1", 6, eligible=False, byes=0),
    )
    result = _result(_request(players))
    assert result.byes == ("p4",)
    assert result.unpaired_players == ("x1",)
    assert _board_pairs(result) == [("p1", "p3"), ("p2", "p5")]
    bye_event = next(event for event in result.trace if event.kind is TraceEventKind.BYE_ASSIGNED)
    assert bye_event.context["player_id"] == "p4"
    assert bye_event.context["minimum_byes"] == 0
    assert bye_event.context["candidates"] == ("p1", "p2", "p3", "p4")
    assert bye_event.context["eligible_player_count"] == 5


def test_swiss_small_fields_with_byes() -> None:
    empty = _result(_request(()))
    assert empty.boards == ()
    assert empty.byes == ()
    assert empty.unpaired_players == ()

    one = _result(_request((_player("p1", 1),)))
    assert one.boards == ()
    assert one.byes == ("p1",)

    three = _result(_request(_players(3)))
    assert three.byes == ("p3",)
    assert _board_pairs(three) == [("p1", "p2")]


def test_swiss_equal_rank_ties_are_seeded_deterministic_and_input_order_independent() -> None:
    players = tuple(_player(f"p{index}", index, rank=1) for index in range(1, 7))
    reordered = (players[4], players[2], players[5], players[0], players[3], players[1])

    first = _result(_request(players, seed=101))
    second = _result(_request(players, seed=101))
    reordered_result = _result(_request(reordered, seed=101))
    assert first == second == reordered_result

    tie_events = [event for event in first.trace if event.kind is TraceEventKind.RANKING_TIE]
    assert len(tie_events) == 1
    assert tie_events[0].context["rank"] == 1
    assert tie_events[0].context["players"] == ("p1", "p2", "p3", "p4", "p5", "p6")

    arrangements = {
        tuple(board.players for board in _result(_request(players, seed=seed)).boards)
        for seed in range(1, 20)
    }
    assert len(arrangements) > 1


def test_swiss_deterministic_replay_including_promotions_bye_and_repeats() -> None:
    players = (
        _player("p1", 1, score=4, previous_opponents=("p2",)),
        _player("p2", 2, score=4, previous_opponents=("p1",)),
        _player("p3", 3, score=4),
        _player("p4", 4, score=2),
        _player("p5", 5, score=2, byes=1),
        _player("p6", 6, score=2),
        _player("p7", 7, score=0),
        _player("p8", 8, score=0),
        _player("p9", 9, score=0),
    )
    reordered = (
        players[5],
        players[0],
        players[8],
        players[2],
        players[6],
        players[4],
        players[1],
        players[7],
        players[3],
    )
    request = _request(players, allowed_repeats=1, seed=77)
    reordered_request = _request(reordered, allowed_repeats=1, seed=77)
    first = _result(request)
    second = _result(request)
    reordered_result = _result(reordered_request)
    assert first == second == reordered_result
    assert first.byes == ("p9",)
    assert any(event.kind is TraceEventKind.GROUP_PROMOTION for event in first.trace)
    assert serialize_trace(first.trace) == serialize_trace(reordered_result.trace)


def test_swiss_requires_explicit_seed_and_as_of_round() -> None:
    players = _players(4)
    missing_seed = _failure(_request(players, seed=None))
    assert {item.code for item in missing_seed.diagnostics} == {DiagnosticCode.SEED_REQUIRED}
    assert missing_seed.diagnostics[0].context["strategy"] == "swiss"
    assert missing_seed.diagnostics[0].context["version"] == "1"

    missing_snapshot = _failure(_request(players, as_of_round=None))
    assert {item.code for item in missing_snapshot.diagnostics} == {
        DiagnosticCode.AS_OF_ROUND_REQUIRED
    }
    assert missing_snapshot.diagnostics[0].context["strategy"] == "swiss"
    assert missing_snapshot.diagnostics[0].context["version"] == "1"


def test_swiss_serialization_is_canonical_and_includes_options() -> None:
    players = (
        _player("p2", 2, rank=2, score=2, previous_opponents=("p1",)),
        _player("p1", 1, rank=1, score=2, previous_opponents=("p2",)),
    )
    request = _request(
        players,
        options=SwissOptions(allowed_repeats=2),
        as_of_round=3,
    )
    reordered = _request(
        (players[1], players[0]),
        options=SwissOptions(allowed_repeats=2),
        as_of_round=3,
    )
    text = serialize_request(request)
    assert text == serialize_request(reordered)
    payload = json.loads(text)
    assert payload["strategy"] == {"identifier": "swiss", "version": "1"}
    assert payload["options"] == {"kind": "swiss", "allowed_repeats": 2}
    assert payload["as_of_round"] == 3

    default_payload = json.loads(serialize_request(_request(players, options=SwissOptions())))
    assert default_payload["options"] == {"kind": "swiss", "allowed_repeats": 0}

    result = _result(request)
    trace_text = serialize_trace(result.trace)
    assert trace_text == serialize_trace(result.trace)
    assert json.loads(trace_text)[0]["kind"] == "score_group_formed"


def test_swiss_rejects_invalid_options_and_wrong_option_types() -> None:
    invalid_values: tuple[object, ...] = (-1, True, False, "1", 1.5, None)
    for value in invalid_values:
        request = _request(
            _players(4),
            options=SwissOptions(allowed_repeats=cast(int, value)),
        )
        diagnostics = validate_request(request)
        assert diagnostics
        assert {item.code for item in diagnostics} == {DiagnosticCode.INVALID_STRATEGY_OPTIONS}
        failed = _failure(request)
        diagnostic = failed.diagnostics[0]
        assert diagnostic.code is DiagnosticCode.INVALID_STRATEGY_OPTIONS
        assert diagnostic.context["strategy"] == "swiss"
        assert diagnostic.context["version"] == "1"
        assert diagnostic.context["option"] == "allowed_repeats"
        assert diagnostic.context["expected"] == "non-negative integer"

    cases = (
        (
            MANUAL_STRATEGY,
            SwissOptions(),
            "ManualOptions",
            "SwissOptions",
        ),
        (
            SWISS_STRATEGY,
            ManualOptions(),
            "SwissOptions",
            "ManualOptions",
        ),
        (
            SWISS_STRATEGY,
            KingOfTheHillOptions(),
            "SwissOptions",
            "KingOfTheHillOptions",
        ),
        (
            KING_OF_THE_HILL_STRATEGY,
            SwissOptions(),
            "KingOfTheHillOptions",
            "SwissOptions",
        ),
    )
    for strategy, options, expected, actual in cases:
        request = PairingRequest(
            ruleset=RulesetRef("wespa", "0.1"),
            division_id="open",
            round_number=1,
            players=_players(4),
            strategy=strategy,
            options=options,
            seed=1,
            as_of_round=0,
        )
        failed = _failure(request)
        diagnostic = failed.diagnostics[0]
        assert diagnostic.code is DiagnosticCode.INVALID_STRATEGY_OPTIONS
        assert diagnostic.context["expected_options"] == expected
        assert diagnostic.context["actual_options"] == actual


def test_swiss_registry_version_and_public_exports() -> None:
    assert StrategyRef("swiss", "1") == SWISS_STRATEGY
    assert SWISS_STRATEGY in registered_strategies()

    failed = _failure(
        _request(
            _players(4),
            strategy=StrategyRef("swiss", "2"),
            options=SwissOptions(),
        )
    )
    diagnostic = failed.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNSUPPORTED_STRATEGY_VERSION
    assert diagnostic.context["strategy"] == "swiss"
    assert diagnostic.context["version"] == "2"
    assert diagnostic.context["supported_versions"] == ("1",)

    expected_exports = {
        "SWISS_STRATEGY",
        "SwissOptions",
        "TraceEventKind",
    }
    assert expected_exports <= set(pairing.__all__)
    for name in expected_exports:
        assert getattr(pairing, name) is not None
    assert {
        TraceEventKind.SCORE_GROUP_FORMED,
        TraceEventKind.GROUP_PROMOTION,
        TraceEventKind.GROUP_FLOAT,
        TraceEventKind.SCORE_GROUP_MERGED,
        TraceEventKind.WHOLE_DIVISION_FALLBACK,
        TraceEventKind.REPEAT_USED,
    } <= set(TraceEventKind)
