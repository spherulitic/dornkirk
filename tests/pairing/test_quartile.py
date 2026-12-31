import json
from typing import cast

import pytest

import dornkirk.pairing as pairing
from dornkirk.pairing import (
    KING_OF_THE_HILL_STRATEGY,
    QUARTILE_STRATEGY,
    DiagnosticCode,
    KingOfTheHillOptions,
    PairingFailure,
    PairingOptions,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    QuartileOptions,
    RulesetRef,
    StrategyRef,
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
    eligible: bool = True,
    byes: int = 0,
    firsts: int = 0,
    seconds: int = 0,
) -> PairingPlayer:
    return PairingPlayer(
        player_id=player_id,
        display_number=display_number,
        eligible=eligible,
        history=PlayerHistory(
            rank=display_number if rank is None else rank,
            byes=byes,
            first_player_count=firsts,
            second_player_count=seconds,
        ),
    )


def _players(count: int) -> tuple[PairingPlayer, ...]:
    return tuple(_player(str(index), index) for index in range(1, count + 1))


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    options: PairingOptions | None = None,
    strategy: StrategyRef = QUARTILE_STRATEGY,
    round_number: int = 1,
    seed: int | None = 2026,
    as_of_round: int | None = 0,
) -> PairingRequest:
    if options is None:
        options = QuartileOptions()
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=round_number,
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


def _groups(result: PairingResult) -> list[tuple[str, ...]]:
    return [
        cast(tuple[str, ...], event.context["players"])
        for event in result.trace
        if event.kind is TraceEventKind.QUARTILE_GROUP_FORMED
    ]


def _pairs(result: PairingResult) -> list[tuple[str, str]]:
    return [board.players for board in result.boards]


def _block_rounds(
    players: tuple[PairingPlayer, ...],
    *,
    block_start_round: int = 1,
    seed: int = 2026,
) -> list[PairingResult]:
    results: list[PairingResult] = []
    for offset in range(3):
        results.append(
            _result(
                _request(
                    players,
                    options=QuartileOptions(block_start_round=block_start_round),
                    round_number=block_start_round + offset,
                    seed=seed,
                )
            )
        )
    return results


@pytest.mark.parametrize(
    ("count", "expected_groups"),
    [
        (8, [("1", "4", "5", "8"), ("2", "3", "6", "7")]),
        (9, [("1", "4", "5", "9"), ("2", "3", "6", "7", "8")]),
        (10, [("1", "6", "7", "10"), ("2", "3", "4", "5", "8", "9")]),
        (11, [("1", "6", "7", "11"), ("2", "5", "8", "10"), ("3", "4", "9")]),
        (
            12,
            [
                ("1", "6", "7", "12"),
                ("2", "5", "8", "11"),
                ("3", "4", "9", "10"),
            ],
        ),
        (
            13,
            [
                ("1", "6", "7", "13"),
                ("2", "5", "8", "12"),
                ("3", "4", "9", "10", "11"),
            ],
        ),
        (
            14,
            [
                ("1", "8", "9", "14"),
                ("2", "7", "10", "13"),
                ("3", "4", "5", "6", "11", "12"),
            ],
        ),
        (
            15,
            [
                ("1", "8", "9", "15"),
                ("2", "7", "10", "14"),
                ("3", "6", "11", "13"),
                ("4", "5", "12"),
            ],
        ),
    ],
)
def test_quartile_fields_8_through_15_have_expected_shapes_and_examples(
    count: int,
    expected_groups: list[tuple[str, ...]],
) -> None:
    result = _result(_request(_players(count)))
    assert _groups(result) == expected_groups
    if count % 2 == 0:
        assert result.byes == ()
    else:
        assert len(result.byes) == 1
    assert result.unpaired_players == ()
    assert [board.number for board in result.boards] == list(range(1, count // 2 + 1))
    constructed = next(
        event for event in result.trace if event.kind is TraceEventKind.QUARTILE_CONSTRUCTED
    )
    assert constructed.context["eligible_player_count"] == count
    assert constructed.context["group_sizes"] == tuple(str(len(group)) for group in expected_groups)
    assert len(
        [event for event in result.trace if event.kind is TraceEventKind.QUARTILE_GROUP_FORMED]
    ) == len(expected_groups)


def test_quartile_12_player_example_board_order_for_all_three_rounds() -> None:
    players = _players(12)
    results = _block_rounds(players)
    assert [_groups(result) for result in results] == [
        [("1", "6", "7", "12"), ("2", "5", "8", "11"), ("3", "4", "9", "10")]
    ] * 3
    assert [_pairs(result) for result in results] == [
        [
            ("1", "12"),
            ("6", "7"),
            ("2", "11"),
            ("5", "8"),
            ("3", "10"),
            ("4", "9"),
        ],
        [
            ("1", "7"),
            ("6", "12"),
            ("2", "8"),
            ("5", "11"),
            ("3", "9"),
            ("4", "10"),
        ],
        [
            ("1", "6"),
            ("7", "12"),
            ("2", "5"),
            ("8", "11"),
            ("3", "4"),
            ("9", "10"),
        ],
    ]
    for result in results:
        assert result.byes == ()
        assert result.unpaired_players == ()
        assert [board.number for board in result.boards] == [1, 2, 3, 4, 5, 6]
        for board in result.boards:
            assert board.first_player_id in board.players


def test_quartile_13_player_example_groups_byes_and_board_order_all_rounds() -> None:
    players = _players(13)
    results = _block_rounds(players)
    expected_groups = [("1", "6", "7", "13"), ("2", "5", "8", "12"), ("3", "4", "9", "10", "11")]
    assert [_groups(result) for result in results] == [expected_groups] * 3
    assert [_pairs(result) for result in results] == [
        [
            ("1", "13"),
            ("6", "7"),
            ("2", "12"),
            ("5", "8"),
            ("3", "11"),
            ("4", "10"),
        ],
        [
            ("1", "7"),
            ("6", "13"),
            ("2", "8"),
            ("5", "12"),
            ("3", "10"),
            ("4", "9"),
        ],
        [
            ("1", "6"),
            ("7", "13"),
            ("2", "5"),
            ("8", "12"),
            ("3", "4"),
            ("9", "11"),
        ],
    ]
    assert [result.byes for result in results] == [("9",), ("11",), ("10",)]


def test_quartile_group_of_five_byes_go_to_lowest_seeded_three_once_each() -> None:
    results = _block_rounds(_players(13))
    byes = [result.byes for result in results]
    assert byes == [("9",), ("11",), ("10",)]
    assert {player_id for result in results for player_id in result.byes} == {"9", "10", "11"}
    assert all(len(result.byes) == 1 for result in results)
    for result in results:
        bye_event = next(
            event for event in result.trace if event.kind is TraceEventKind.BYE_ASSIGNED
        )
        assert bye_event.context["player_id"] == result.byes[0]
        assert bye_event.context["group_size"] == 5
        assert bye_event.context["reason"] == "quartile_fixed_schedule"
        assert bye_event.context["counts_as_tournament_bye"] is True


def test_quartile_group_of_six_uses_documented_no_repeat_partial_round_robin() -> None:
    players = _players(10)
    group_six = {"2", "3", "4", "5", "8", "9"}
    results = _block_rounds(players)
    assert [_pairs(result) for result in results] == [
        [("1", "10"), ("6", "7"), ("2", "9"), ("3", "8"), ("4", "5")],
        [("1", "7"), ("6", "10"), ("2", "8"), ("3", "4"), ("5", "9")],
        [("1", "6"), ("7", "10"), ("2", "5"), ("3", "9"), ("4", "8")],
    ]
    seen_pairs: set[frozenset[str]] = set()
    appearances: dict[str, int] = dict.fromkeys(group_six, 0)
    for result in results:
        assert result.byes == ()
        group_boards = [board for board in result.boards if set(board.players) <= group_six]
        assert len(group_boards) == 3
        for board in group_boards:
            pair_key = frozenset(board.players)
            assert pair_key not in seen_pairs
            seen_pairs.add(pair_key)
            for player_id in board.players:
                appearances[player_id] += 1
    assert len(seen_pairs) == 9
    assert appearances == dict.fromkeys(group_six, 3)


def test_quartile_group_of_three_plus_bye_is_complete_round_robin_with_one_bye_each() -> None:
    results = _block_rounds(_players(11))
    assert [result.byes for result in results] == [("4",), ("9",), ("3",)]
    group_three = {"3", "4", "9"}
    seen_pairs: list[frozenset[str]] = []
    byes: list[str] = []
    for result in results:
        byes.extend(result.byes)
        group_boards = [board for board in result.boards if set(board.players) <= group_three]
        assert len(group_boards) == 1
        seen_pairs.append(frozenset(group_boards[0].players))
    assert seen_pairs == [
        frozenset(("3", "9")),
        frozenset(("3", "4")),
        frozenset(("4", "9")),
    ]
    assert sorted(byes) == ["3", "4", "9"]
    assert len(set(byes)) == 3
    assert len(set(seen_pairs)) == 3
    assert all(result.unpaired_players == () for result in results)


def test_quartile_below_minimum_field_size_refuses_with_no_draw() -> None:
    players = (*_players(7), _player("x1", 8, eligible=False))
    failure = _failure(_request(players))
    assert len(failure.diagnostics) == 1
    diagnostic = failure.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.NO_LEGAL_DRAW
    assert diagnostic.context["strategy"] == "quartile"
    assert diagnostic.context["version"] == "1"
    assert diagnostic.context["eligible_player_count"] == 7
    assert diagnostic.context["minimum_eligible_player_count"] == 8
    assert diagnostic.context["reason"] == "below_minimum_field_size"
    assert "at least 8 eligible players" in diagnostic.message


def test_quartile_requires_explicit_seed_and_as_of_round() -> None:
    players = _players(8)
    missing_seed = _failure(_request(players, seed=None))
    assert {item.code for item in missing_seed.diagnostics} == {DiagnosticCode.SEED_REQUIRED}
    assert missing_seed.diagnostics[0].context["strategy"] == "quartile"
    assert missing_seed.diagnostics[0].context["version"] == "1"

    missing_snapshot = _failure(_request(players, as_of_round=None))
    assert {item.code for item in missing_snapshot.diagnostics} == {
        DiagnosticCode.AS_OF_ROUND_REQUIRED
    }
    assert missing_snapshot.diagnostics[0].context["strategy"] == "quartile"
    assert missing_snapshot.diagnostics[0].context["version"] == "1"


@pytest.mark.parametrize("value", [0, -1, True, False, "1", 1.5])
def test_quartile_rejects_invalid_block_start_round_option_values(value: object) -> None:
    request = _request(
        _players(8),
        options=QuartileOptions(block_start_round=cast(int, value)),
    )
    diagnostics = validate_request(request)
    assert {item.code for item in diagnostics} == {DiagnosticCode.INVALID_STRATEGY_OPTIONS}
    diagnostic = diagnostics[0]
    assert diagnostic.context["strategy"] == "quartile"
    assert diagnostic.context["version"] == "1"
    assert diagnostic.context["option"] == "block_start_round"
    assert diagnostic.context["expected"] == "positive integer or None"
    failed = _failure(request)
    assert failed.diagnostics[0].code is DiagnosticCode.INVALID_STRATEGY_OPTIONS


def test_quartile_rejects_rounds_outside_requested_three_round_block() -> None:
    players = _players(8)
    for round_number in (1, 5, 9):
        request = _request(
            players,
            options=QuartileOptions(block_start_round=2),
            round_number=round_number,
        )
        diagnostics = validate_request(request)
        assert {item.code for item in diagnostics} == {DiagnosticCode.UNSUPPORTED_ROUND_NUMBER}
        diagnostic = diagnostics[0]
        assert diagnostic.context["strategy"] == "quartile"
        assert diagnostic.context["round_number"] == round_number
        assert diagnostic.context["block_start_round"] == 2
        assert diagnostic.context["block_end_round"] == 4
        assert diagnostic.context["allowed_rounds"] == ("2", "3", "4")
        failed = _failure(request)
        assert failed.diagnostics[0].code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER


def test_quartile_none_block_start_uses_target_round_as_block_start() -> None:
    players = _players(8)
    first = _result(_request(players, options=QuartileOptions(), round_number=5))
    block_event = next(
        event for event in first.trace if event.kind is TraceEventKind.QUARTILE_BLOCK_SELECTED
    )
    assert block_event.context["block_start_round"] == 5
    assert block_event.context["block_end_round"] == 7
    assert block_event.context["round_offset"] == 1
    valid_next = _result(
        _request(
            players,
            options=QuartileOptions(block_start_round=5),
            round_number=7,
        )
    )
    assert _groups(valid_next) == _groups(first)
    invalid_later = _failure(
        _request(
            players,
            options=QuartileOptions(block_start_round=5),
            round_number=8,
        )
    )
    assert invalid_later.diagnostics[0].code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER


def test_quartile_ineligible_players_remain_unpaired() -> None:
    players = (
        *_players(8),
        _player("x2", 10, rank=1, eligible=False),
        _player("x1", 9, rank=2, eligible=False),
    )
    result = _result(_request(players))
    assert _groups(result) == [("1", "4", "5", "8"), ("2", "3", "6", "7")]
    assert result.unpaired_players == ("x1", "x2")
    assert all("x1" not in board.players and "x2" not in board.players for board in result.boards)
    assert result.byes == ()


def test_quartile_equal_rank_ties_are_seeded_and_input_order_independent() -> None:
    players = tuple(_player(f"p{index}", index, rank=1) for index in range(1, 11))
    reordered = (
        players[7],
        players[2],
        players[9],
        players[0],
        players[5],
        players[3],
        players[8],
        players[1],
        players[6],
        players[4],
    )
    first = _result(_request(players, seed=101))
    second = _result(_request(players, seed=101))
    reordered_result = _result(_request(reordered, seed=101))
    assert first == second == reordered_result
    assert serialize_trace(first.trace) == serialize_trace(reordered_result.trace)

    tie_events = [event for event in first.trace if event.kind is TraceEventKind.RANKING_TIE]
    assert len(tie_events) == 1
    assert tie_events[0].context["rank"] == 1
    assert tie_events[0].context["players"] == tuple(f"p{index}" for index in range(1, 11))
    resolved = cast(tuple[str, ...], tie_events[0].context["resolved_order"])
    assert {player_id for group in _groups(first) for player_id in group} == set(resolved)

    arrangements = {tuple(_groups(_result(_request(players, seed=seed)))) for seed in range(1, 20)}
    assert len(arrangements) > 1


def test_quartile_orientation_uses_common_priority_rule_on_every_board() -> None:
    players = list(_players(8))
    players[0] = _player("1", 1, firsts=2, seconds=0)
    players[7] = _player("8", 8, firsts=1, seconds=0)
    result = _result(_request(tuple(players), seed=3))
    orientation_events = [
        event for event in result.trace if event.kind is TraceEventKind.ORIENTATION_SELECTED
    ]
    assert len(orientation_events) == len(result.boards) == 4
    first_board = orientation_events[0]
    assert first_board.context["board_number"] == 1
    assert first_board.context["players"] == ("1", "8")
    assert first_board.context["first_player_id"] == "8"
    assert first_board.context["reason"] == "fewer_firsts"


def test_quartile_serialization_is_canonical_and_includes_options() -> None:
    players = tuple(_player(str(index), index) for index in range(1, 9))
    request = _request(
        players,
        options=QuartileOptions(block_start_round=3),
        round_number=4,
        as_of_round=3,
    )
    reordered = _request(
        tuple(reversed(players)),
        options=QuartileOptions(block_start_round=3),
        round_number=4,
        as_of_round=3,
    )
    text = serialize_request(request)
    assert text == serialize_request(reordered)
    payload = json.loads(text)
    assert payload["strategy"] == {"identifier": "quartile", "version": "1"}
    assert payload["options"] == {"kind": "quartile", "block_start_round": 3}
    assert payload["as_of_round"] == 3

    default_payload = json.loads(serialize_request(_request(players, options=QuartileOptions())))
    assert default_payload["options"] == {"kind": "quartile", "block_start_round": None}

    result = _result(request)
    trace_text = serialize_trace(result.trace)
    assert trace_text == serialize_trace(result.trace)
    assert json.loads(trace_text)[0]["kind"] == "quartile_block_selected"


def test_quartile_emits_structured_trace_for_construction_schedules_byes_and_orientation() -> None:
    request = _request(
        _players(13),
        options=QuartileOptions(block_start_round=1),
        round_number=2,
    )
    result = _result(request)
    kinds = [event.kind for event in result.trace]
    assert kinds.count(TraceEventKind.QUARTILE_BLOCK_SELECTED) == 1
    assert kinds.count(TraceEventKind.QUARTILE_CONSTRUCTED) == 1
    assert kinds.count(TraceEventKind.QUARTILE_GROUP_FORMED) == 3
    assert kinds.count(TraceEventKind.SCHEDULE_SELECTED) == 3
    assert kinds.count(TraceEventKind.BYE_ASSIGNED) == 1
    assert kinds.count(TraceEventKind.BOARD_PAIRED) == 6
    assert kinds.count(TraceEventKind.ORIENTATION_SELECTED) == 6

    block_event = next(
        event for event in result.trace if event.kind is TraceEventKind.QUARTILE_BLOCK_SELECTED
    )
    assert block_event.context["block_start_round"] == 1
    assert block_event.context["block_end_round"] == 3
    assert block_event.context["round_number"] == 2
    assert block_event.context["round_offset"] == 2
    assert block_event.context["as_of_round"] == 0
    assert block_event.context["seed"] == 2026

    constructed = next(
        event for event in result.trace if event.kind is TraceEventKind.QUARTILE_CONSTRUCTED
    )
    assert constructed.context["quartile_sizes"] == ("3", "3", "3", "4")
    assert constructed.context["group_count"] == 3
    assert constructed.context["group_sizes"] == ("4", "4", "5")

    schedule_events = [
        event for event in result.trace if event.kind is TraceEventKind.SCHEDULE_SELECTED
    ]
    assert [event.context["schedule"] for event in schedule_events] == [
        "group_of_4",
        "group_of_4",
        "group_of_5",
    ]
    assert [event.context["round_offset"] for event in schedule_events] == [2, 2, 2]
    assert schedule_events[-1].context["bye_player_id"] == "11"
    bye_event = next(event for event in result.trace if event.kind is TraceEventKind.BYE_ASSIGNED)
    assert bye_event.context["player_id"] == "11"
    assert bye_event.context["round_offset"] == 2
    assert bye_event.context["group_index"] == 2


def test_quartile_replay_continuation_and_invalid_continuation() -> None:
    players = tuple(_player(f"p{index}", index, rank=(index % 4) + 1) for index in range(1, 16))
    reordered = (
        players[11],
        players[0],
        players[14],
        players[6],
        players[3],
        players[9],
        players[1],
        players[13],
        players[8],
        players[2],
        players[10],
        players[5],
        players[12],
        players[4],
        players[7],
    )
    request = _request(
        players,
        options=QuartileOptions(block_start_round=4),
        round_number=6,
        seed=77,
    )
    first = _result(request)
    second = _result(request)
    reordered_result = _result(
        _request(
            reordered,
            options=QuartileOptions(block_start_round=4),
            round_number=6,
            seed=77,
        )
    )
    assert first == second == reordered_result
    assert serialize_trace(first.trace) == serialize_trace(reordered_result.trace)

    group_sets = set()
    all_byes: list[str] = []
    for round_number in (4, 5, 6):
        result = _result(
            _request(
                players,
                options=QuartileOptions(block_start_round=4),
                round_number=round_number,
                seed=77,
            )
        )
        group_sets.add(tuple(_groups(result)))
        all_byes.extend(result.byes)
    assert len(group_sets) == 1
    assert len(all_byes) == 3
    assert len(set(all_byes)) == 3

    invalid = _failure(
        _request(
            players,
            options=QuartileOptions(block_start_round=4),
            round_number=7,
            seed=77,
        )
    )
    assert invalid.diagnostics[0].code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER


def test_quartile_registry_wrong_options_and_public_exports() -> None:
    assert StrategyRef("quartile", "1") == QUARTILE_STRATEGY
    assert QUARTILE_STRATEGY in registered_strategies()

    failed_version = _failure(
        _request(
            _players(8),
            strategy=StrategyRef("quartile", "2"),
            options=QuartileOptions(),
        )
    )
    diagnostic = failed_version.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNSUPPORTED_STRATEGY_VERSION
    assert diagnostic.context["strategy"] == "quartile"
    assert diagnostic.context["version"] == "2"
    assert diagnostic.context["supported_versions"] == ("1",)

    cases = (
        (
            QUARTILE_STRATEGY,
            KingOfTheHillOptions(),
            "QuartileOptions",
            "KingOfTheHillOptions",
        ),
        (
            KING_OF_THE_HILL_STRATEGY,
            QuartileOptions(),
            "KingOfTheHillOptions",
            "QuartileOptions",
        ),
    )
    for strategy, options, expected, actual in cases:
        request = PairingRequest(
            ruleset=RulesetRef("wespa", "0.1"),
            division_id="open",
            round_number=1,
            players=_players(8),
            strategy=strategy,
            options=options,
            seed=1,
            as_of_round=0,
        )
        failed = _failure(request)
        assert failed.diagnostics[0].code is DiagnosticCode.INVALID_STRATEGY_OPTIONS
        assert failed.diagnostics[0].context["expected_options"] == expected
        assert failed.diagnostics[0].context["actual_options"] == actual

    expected_exports = {
        "QUARTILE_STRATEGY",
        "QuartileOptions",
        "TraceEventKind",
    }
    assert expected_exports <= set(pairing.__all__)
    for name in expected_exports:
        assert getattr(pairing, name) is not None
    assert {
        TraceEventKind.QUARTILE_BLOCK_SELECTED,
        TraceEventKind.QUARTILE_CONSTRUCTED,
        TraceEventKind.QUARTILE_GROUP_FORMED,
        TraceEventKind.SCHEDULE_SELECTED,
    } <= set(TraceEventKind)
