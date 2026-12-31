from dornkirk.pairing import (
    KING_OF_THE_HILL_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    DiagnosticCode,
    KingOfTheHillOptions,
    ManualOptions,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    QueenOfTheHillOptions,
    RulesetRef,
    StrategyRef,
    TraceEventKind,
    pair,
    registered_strategies,
    validate_pairing,
)


def _player(
    player_id: str,
    display_number: int,
    *,
    eligible: bool = True,
    byes: int = 0,
    previous_opponents: tuple[str, ...] = (),
    last_round_opponent: str | None = None,
) -> PairingPlayer:
    return PairingPlayer(
        player_id=player_id,
        display_number=display_number,
        eligible=eligible,
        history=PlayerHistory(
            rank=display_number,
            byes=byes,
            previous_opponents=previous_opponents,
            last_round_opponent=last_round_opponent,
        ),
    )


def _players(count: int) -> tuple[PairingPlayer, ...]:
    return tuple(_player(f"p{index}", index) for index in range(1, count + 1))


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    strategy: str = "koth",
    options: ManualOptions | KingOfTheHillOptions | QueenOfTheHillOptions | None = None,
    seed: int | None = 2026,
    as_of_round: int | None = 0,
) -> PairingRequest:
    if options is None:
        options = KingOfTheHillOptions() if strategy == "koth" else QueenOfTheHillOptions()
    strategy_ref = KING_OF_THE_HILL_STRATEGY if strategy == "koth" else QUEEN_OF_THE_HILL_STRATEGY
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=2,
        players=players,
        strategy=strategy_ref,
        options=options,
        seed=seed,
        as_of_round=as_of_round,
    )


def _result(request: PairingRequest) -> PairingResult:
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    assert validate_pairing(request, outcome) == ()
    return outcome


def test_koth_pairs_ranked_players_adjacently_for_even_fields() -> None:
    request = _request(_players(6), strategy="koth")
    result = _result(request)
    assert [board.players for board in result.boards] == [
        ("p1", "p2"),
        ("p3", "p4"),
        ("p5", "p6"),
    ]
    assert [board.number for board in result.boards] == [1, 2, 3]
    assert result.byes == ()
    assert result.unpaired_players == ()


def test_koth_odd_field_assigns_bye_first_then_pairs_remaining_adjacently() -> None:
    request = _request(
        (
            _player("p1", 1),
            _player("p2", 2),
            _player("p3", 3),
            _player("p4", 4, eligible=False),
        ),
        strategy="koth",
    )
    result = _result(request)
    assert result.byes == ("p3",)
    assert [board.players for board in result.boards] == [("p1", "p2")]
    assert result.unpaired_players == ("p4",)

    result5 = _result(_request(_players(5), strategy="koth"))
    assert result5.byes == ("p5",)
    assert [board.players for board in result5.boards] == [("p1", "p2"), ("p3", "p4")]


def test_koth_nine_player_bye_example_from_rule_profile() -> None:
    players = tuple(
        _player(f"p{index}", index, byes=1 if index >= 4 else 0) for index in range(1, 10)
    )
    request = _request(players, strategy="koth")
    result = _result(request)
    assert result.byes == ("p3",)
    assert [board.players for board in result.boards] == [
        ("p1", "p2"),
        ("p4", "p5"),
        ("p6", "p7"),
        ("p8", "p9"),
    ]
    assert result.unpaired_players == ()


def test_koth_small_fields() -> None:
    empty = _result(_request((), strategy="koth"))
    assert empty.boards == ()
    assert empty.byes == ()
    assert empty.unpaired_players == ()

    one = _result(_request((_player("p1", 1),), strategy="koth"))
    assert one.boards == ()
    assert one.byes == ("p1",)

    two = _result(_request(_players(2), strategy="koth"))
    assert [board.players for board in two.boards] == [("p1", "p2")]
    assert two.byes == ()


def test_qoth_pairs_ranked_blocks_of_four_as_one_three_two_four() -> None:
    request = _request(_players(8), strategy="qoth")
    result = _result(request)
    assert [board.players for board in result.boards] == [
        ("p1", "p3"),
        ("p2", "p4"),
        ("p5", "p7"),
        ("p6", "p8"),
    ]
    assert [board.number for board in result.boards] == [1, 2, 3, 4]
    assert result.byes == ()


def test_qoth_pairs_even_tail_of_two_together() -> None:
    six = _result(_request(_players(6), strategy="qoth"))
    assert [board.players for board in six.boards] == [
        ("p1", "p3"),
        ("p2", "p4"),
        ("p5", "p6"),
    ]

    ten = _result(_request(_players(10), strategy="qoth"))
    assert [board.players for board in ten.boards] == [
        ("p1", "p3"),
        ("p2", "p4"),
        ("p5", "p7"),
        ("p6", "p8"),
        ("p9", "p10"),
    ]


def test_qoth_odd_fields_assign_bye_first_then_apply_pattern() -> None:
    five = _result(_request(_players(5), strategy="qoth"))
    assert five.byes == ("p5",)
    assert [board.players for board in five.boards] == [("p1", "p3"), ("p2", "p4")]

    seven = _result(_request(_players(7), strategy="qoth"))
    assert seven.byes == ("p7",)
    assert [board.players for board in seven.boards] == [
        ("p1", "p3"),
        ("p2", "p4"),
        ("p5", "p6"),
    ]

    one = _result(_request((_player("p1", 1),), strategy="qoth"))
    assert one.boards == ()
    assert one.byes == ("p1",)


def test_koth_and_qoth_ignore_repeat_history_completely() -> None:
    repeated = (
        _player(
            "p1",
            1,
            previous_opponents=("p2", "p2", "p2", "p3", "p4"),
            last_round_opponent="p2",
        ),
        _player(
            "p2",
            2,
            previous_opponents=("p1", "p1", "p1", "p3", "p4"),
            last_round_opponent="p1",
        ),
        _player("p3", 3, previous_opponents=("p1", "p2", "p4"), last_round_opponent="p4"),
        _player("p4", 4, previous_opponents=("p1", "p2", "p3"), last_round_opponent="p3"),
    )
    koth = _result(_request(repeated, strategy="koth"))
    assert koth.byes == ()
    assert [board.players for board in koth.boards] == [("p1", "p2"), ("p3", "p4")]

    qoth = _result(_request(repeated, strategy="qoth"))
    assert qoth.byes == ()
    assert [board.players for board in qoth.boards] == [("p1", "p3"), ("p2", "p4")]


def test_koth_and_qoth_emit_structured_board_and_orientation_trace() -> None:
    players = (
        _player("p1", 1, previous_opponents=("p2", "p2")),
        _player("p2", 2),
        _player("p3", 3),
    )
    result = _result(_request(players, strategy="koth", seed=7))
    assert result.byes == ("p3",)
    kinds = [event.kind for event in result.trace]
    assert kinds == [
        TraceEventKind.BYE_ASSIGNED,
        TraceEventKind.BOARD_PAIRED,
        TraceEventKind.ORIENTATION_SELECTED,
    ]
    board_event, orientation_event = result.trace[1], result.trace[2]
    assert board_event.context["board_number"] == 1
    assert board_event.context["players"] == ("p1", "p2")
    assert orientation_event.context["board_number"] == 1
    assert orientation_event.context["first_player_id"] == result.boards[0].first_player_id
    assert orientation_event.context["reason"] in {
        "fewer_firsts",
        "more_seconds",
        "seeded_random",
    }


def test_new_strategies_reject_wrong_option_types() -> None:
    cases = (
        (
            KING_OF_THE_HILL_STRATEGY,
            QueenOfTheHillOptions(),
            "KingOfTheHillOptions",
            "QueenOfTheHillOptions",
        ),
        (
            QUEEN_OF_THE_HILL_STRATEGY,
            KingOfTheHillOptions(),
            "QueenOfTheHillOptions",
            "KingOfTheHillOptions",
        ),
        (
            KING_OF_THE_HILL_STRATEGY,
            ManualOptions(),
            "KingOfTheHillOptions",
            "ManualOptions",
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
        outcome = pair(request)
        assert isinstance(outcome, PairingFailure)
        diagnostic = outcome.diagnostics[0]
        assert diagnostic.code is DiagnosticCode.INVALID_STRATEGY_OPTIONS
        assert diagnostic.context["expected_options"] == expected
        assert diagnostic.context["actual_options"] == actual
        assert diagnostic.context["strategy"] == strategy.identifier


def test_new_strategy_versions_and_registry_are_explicit() -> None:
    for identifier in ("king_of_the_hill", "queen_of_the_hill"):
        assert StrategyRef(identifier, "1") in registered_strategies()
        request = PairingRequest(
            ruleset=RulesetRef("wespa", "0.1"),
            division_id="open",
            round_number=1,
            players=_players(4),
            strategy=StrategyRef(identifier, "2"),
            options=(
                KingOfTheHillOptions()
                if identifier == "king_of_the_hill"
                else QueenOfTheHillOptions()
            ),
            seed=1,
            as_of_round=0,
        )
        outcome = pair(request)
        assert isinstance(outcome, PairingFailure)
        diagnostic = outcome.diagnostics[0]
        assert diagnostic.code is DiagnosticCode.UNSUPPORTED_STRATEGY_VERSION
        assert diagnostic.context["strategy"] == identifier
        assert diagnostic.context["version"] == "2"
        assert diagnostic.context["supported_versions"] == ("1",)
