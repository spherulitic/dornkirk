from dornkirk.pairing import (
    KING_OF_THE_HILL_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    DiagnosticCode,
    KingOfTheHillOptions,
    PairingFailure,
    PairingOptions,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    QueenOfTheHillOptions,
    RulesetRef,
    TraceEventKind,
    pair,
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
    previous_opponents: tuple[str, ...] = (),
    last_round_opponent: str | None = None,
) -> PairingPlayer:
    return PairingPlayer(
        player_id=player_id,
        display_number=display_number,
        eligible=eligible,
        history=PlayerHistory(
            rank=display_number if rank is None else rank,
            byes=byes,
            previous_opponents=previous_opponents,
            first_player_count=firsts,
            second_player_count=seconds,
            last_round_opponent=last_round_opponent,
        ),
    )


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    strategy: str = "koth",
    seed: int | None = 17,
    as_of_round: int | None = 0,
    options: PairingOptions | None = None,
) -> PairingRequest:
    if options is None:
        options = KingOfTheHillOptions() if strategy == "koth" else QueenOfTheHillOptions()
    strategy_ref = KING_OF_THE_HILL_STRATEGY if strategy == "koth" else QUEEN_OF_THE_HILL_STRATEGY
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=1,
        players=players,
        strategy=strategy_ref,
        options=options,
        seed=seed,
        as_of_round=as_of_round,
    )


def _result(request: PairingRequest) -> PairingResult:
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    return outcome


def test_ranking_orders_by_rank_ascending_not_display_or_input_order() -> None:
    players = (
        _player("p1", 1, rank=4),
        _player("p2", 2, rank=1),
        _player("p3", 3, rank=2),
        _player("p4", 4, rank=3),
    )
    result = _result(_request(players))
    assert [board.players for board in result.boards] == [
        ("p2", "p3"),
        ("p4", "p1"),
    ]
    assert [board.number for board in result.boards] == [1, 2]


def test_equal_rank_ties_are_seeded_and_canonical_input_order_independent() -> None:
    players = (
        _player("p3", 3, rank=1),
        _player("p1", 1, rank=1),
        _player("p4", 4, rank=1),
        _player("p2", 2, rank=1),
    )
    reordered = (players[2], players[0], players[3], players[1])

    first = _result(_request(players, seed=23))
    second = _result(_request(players, seed=23))
    reordered_result = _result(_request(reordered, seed=23))
    assert first == second == reordered_result

    trace_events = [event for event in first.trace if event.kind is TraceEventKind.RANKING_TIE]
    assert len(trace_events) == 1
    event = trace_events[0]
    assert event.context["rank"] == 1
    assert event.context["players"] == ("p1", "p2", "p3", "p4")
    resolved = event.context["resolved_order"]
    assert isinstance(resolved, tuple)
    assert {player_id for board in first.boards for player_id in board.players} == set(resolved)

    arrangements = {
        tuple(board.players for board in _result(_request(players, seed=seed)).boards)
        for seed in range(1, 25)
    }
    assert len(arrangements) > 1


def test_ranking_tie_breaks_are_deterministic_and_independent_of_input_order() -> None:
    players = tuple(_player(f"p{index}", index, rank=1) for index in range(1, 7))
    shuffled_input = (players[5], players[2], players[0], players[4], players[1], players[3])
    first = _result(_request(players, seed=101))
    second = _result(_request(shuffled_input, seed=101))
    assert first == second
    resolved = next(
        event.context["resolved_order"]
        for event in first.trace
        if event.kind is TraceEventKind.RANKING_TIE
    )
    assert isinstance(resolved, tuple)
    assert resolved == tuple(player_id for board in first.boards for player_id in board.players)


def test_ranked_strategies_require_explicit_seed() -> None:
    players = tuple(_player(f"p{index}", index) for index in range(1, 5))
    for strategy, options in (
        ("koth", KingOfTheHillOptions()),
        ("qoth", QueenOfTheHillOptions()),
    ):
        outcome = pair(_request(players, strategy=strategy, seed=None, options=options))
        assert isinstance(outcome, PairingFailure)
        assert {item.code for item in outcome.diagnostics} == {DiagnosticCode.SEED_REQUIRED}
        diagnostic = outcome.diagnostics[0]
        assert diagnostic.context["strategy"] == (
            "king_of_the_hill" if strategy == "koth" else "queen_of_the_hill"
        )
        assert diagnostic.context["version"] == "1"


def test_ranked_strategies_require_explicit_as_of_round_snapshot() -> None:
    players = tuple(_player(f"p{index}", index) for index in range(1, 5))
    for strategy, options in (
        ("koth", KingOfTheHillOptions()),
        ("qoth", QueenOfTheHillOptions()),
    ):
        outcome = pair(_request(players, strategy=strategy, as_of_round=None, options=options))
        assert isinstance(outcome, PairingFailure)
        assert {item.code for item in outcome.diagnostics} == {DiagnosticCode.AS_OF_ROUND_REQUIRED}
        assert outcome.diagnostics[0].context["strategy"] == (
            "king_of_the_hill" if strategy == "koth" else "queen_of_the_hill"
        )


def test_bye_selects_lowest_ranked_among_fewest_byes_and_ignores_ineligible() -> None:
    players = (
        _player("p1", 1, rank=1, byes=1),
        _player("p2", 2, rank=2, byes=0),
        _player("p3", 3, rank=3, byes=0),
        _player("p4", 4, rank=4, byes=0),
        _player("p5", 5, rank=5, byes=1),
        _player("x1", 6, rank=0, eligible=False, byes=0),
    )
    result = _result(_request(players))
    assert result.byes == ("p4",)
    assert result.unpaired_players == ("x1",)
    assert [board.players for board in result.boards] == [("p1", "p2"), ("p3", "p5")]
    bye_event = next(event for event in result.trace if event.kind is TraceEventKind.BYE_ASSIGNED)
    assert bye_event.context["player_id"] == "p4"
    assert bye_event.context["byes"] == 0
    assert bye_event.context["minimum_byes"] == 0
    assert bye_event.context["candidates"] == ("p2", "p3", "p4")


def test_orientation_fewer_firsts_has_priority_over_more_seconds() -> None:
    players = (
        _player("p1", 1, firsts=1, seconds=0),
        _player("p2", 2, firsts=2, seconds=5),
    )
    result = _result(_request(players, seed=1))
    board = result.boards[0]
    assert board.first_player_id == "p1"
    orientation = next(
        event for event in result.trace if event.kind is TraceEventKind.ORIENTATION_SELECTED
    )
    assert orientation.context["reason"] == "fewer_firsts"
    assert orientation.context["first_player_id"] == "p1"

    reverse = _result(
        _request(
            (
                _player("p1", 1, firsts=3, seconds=0),
                _player("p2", 2, firsts=1, seconds=0),
            ),
            seed=1,
        )
    )
    assert reverse.boards[0].first_player_id == "p2"


def test_orientation_more_seconds_breaks_equal_first_tie() -> None:
    players = (
        _player("p1", 1, firsts=1, seconds=2),
        _player("p2", 2, firsts=1, seconds=0),
    )
    result = _result(_request(players, seed=1))
    assert result.boards[0].first_player_id == "p1"
    orientation = next(
        event for event in result.trace if event.kind is TraceEventKind.ORIENTATION_SELECTED
    )
    assert orientation.context["reason"] == "more_seconds"

    reverse = _result(
        _request(
            (
                _player("p1", 1, firsts=1, seconds=0),
                _player("p2", 2, firsts=1, seconds=4),
            ),
            seed=1,
        )
    )
    assert reverse.boards[0].first_player_id == "p2"


def test_orientation_equal_history_uses_deterministic_seeded_fallback() -> None:
    players = (
        _player("p1", 1, firsts=1, seconds=1),
        _player("p2", 2, firsts=1, seconds=1),
    )
    first = _result(_request(players, seed=99))
    second = _result(_request(players, seed=99))
    assert first == second
    orientation = next(
        event for event in first.trace if event.kind is TraceEventKind.ORIENTATION_SELECTED
    )
    assert orientation.context["reason"] == "seeded_random"
    assert orientation.context["first_player_id"] == first.boards[0].first_player_id

    choices = {
        _result(_request(players, seed=seed)).boards[0].first_player_id for seed in range(1, 30)
    }
    assert choices == {"p1", "p2"}
