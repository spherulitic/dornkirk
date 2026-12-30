from dornkirk.pairing import (
    ROUND_ROBIN_STRATEGY,
    DiagnosticCode,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    RoundRobinOptions,
    RulesetRef,
    SeededRandomOptions,
    pair,
    validate_pairing,
)


def _player(player_id: str, display_number: int, *, eligible: bool = True) -> PairingPlayer:
    return PairingPlayer(player_id, display_number, eligible=eligible)


def _players(count: int) -> tuple[PairingPlayer, ...]:
    return tuple(_player(f"p{index}", index) for index in range(1, count + 1))


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    round_number: int,
    options: SeededRandomOptions | RoundRobinOptions | None = None,
) -> PairingRequest:
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=round_number,
        players=players,
        strategy=ROUND_ROBIN_STRATEGY,
        options=options if options is not None else RoundRobinOptions(),
    )


def _assert_failure(outcome: PairingResult | PairingFailure) -> PairingFailure:
    assert isinstance(outcome, PairingFailure)
    assert outcome.diagnostics
    return outcome


def _round_result(players: tuple[PairingPlayer, ...], round_number: int) -> PairingResult:
    request = _request(players, round_number=round_number)
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    assert validate_pairing(request, outcome) == ()
    return outcome


def test_round_robin_even_field_full_schedule_has_unique_opponents() -> None:
    players = _players(4)
    seen_pairs: set[frozenset[str]] = set()
    for round_number in range(1, 4):
        result = _round_result(players, round_number)
        assert len(result.boards) == 2
        assert result.byes == ()
        assert result.unpaired_players == ()
        assert [board.number for board in result.boards] == [1, 2]
        for board in result.boards:
            assert board.first_player_id in board.players
            pair_key = frozenset(board.players)
            assert pair_key not in seen_pairs
            seen_pairs.add(pair_key)
    assert len(seen_pairs) == 6


def test_round_robin_odd_field_full_schedule_rotates_bye_and_meets_everyone() -> None:
    players = _players(5)
    byes: list[str] = []
    seen_pairs: set[frozenset[str]] = set()
    for round_number in range(1, 6):
        result = _round_result(players, round_number)
        assert len(result.boards) == 2
        assert len(result.byes) == 1
        byes.extend(result.byes)
        for board in result.boards:
            assert board.first_player_id in board.players
            pair_key = frozenset(board.players)
            assert pair_key not in seen_pairs
            seen_pairs.add(pair_key)
    assert sorted(byes) == ["p1", "p2", "p3", "p4", "p5"]
    assert len(seen_pairs) == 10


def test_round_robin_is_deterministic_and_canonicalizes_input_order() -> None:
    players = _players(6)
    reversed_players = tuple(reversed(players))
    first = pair(_request(players, round_number=4))
    second = pair(_request(players, round_number=4))
    reordered = pair(_request(reversed_players, round_number=4))
    assert isinstance(first, PairingResult)
    assert first == second == reordered


def test_round_robin_refuses_unsupported_round_numbers() -> None:
    even_players = _players(4)
    even_failure = _assert_failure(pair(_request(even_players, round_number=4)))
    even_diag = even_failure.diagnostics[0]
    assert even_diag.code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER
    assert even_diag.context["round_number"] == 4
    assert even_diag.context["max_supported_rounds"] == 3
    assert even_diag.context["eligible_player_count"] == 4
    assert even_diag.context["strategy"] == "round_robin"

    odd_players = _players(5)
    odd_failure = _assert_failure(pair(_request(odd_players, round_number=6)))
    odd_diag = odd_failure.diagnostics[0]
    assert odd_diag.code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER
    assert odd_diag.context["max_supported_rounds"] == 5


def test_round_robin_zero_field_fails_with_unsupported_round_diagnostic() -> None:
    failure = _assert_failure(pair(_request((), round_number=1)))
    diagnostic = failure.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER
    assert diagnostic.context["eligible_player_count"] == 0
    assert diagnostic.context["max_supported_rounds"] == 0
    assert diagnostic.context["round_number"] == 1


def test_round_robin_one_player_gets_bye_then_round_two_is_unsupported() -> None:
    players = (_player("p1", 1), _player("p2", 2, eligible=False))
    result = _round_result(players, 1)
    assert result.boards == ()
    assert result.byes == ("p1",)
    assert result.unpaired_players == ("p2",)

    failure = _assert_failure(pair(_request(players, round_number=2)))
    assert failure.diagnostics[0].code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER
    assert failure.diagnostics[0].context["max_supported_rounds"] == 1


def test_round_robin_two_players_single_round_then_refuses_repeat() -> None:
    players = _players(2)
    result = _round_result(players, 1)
    assert len(result.boards) == 1
    assert result.boards[0].players == ("p1", "p2")
    assert result.byes == ()

    failure = _assert_failure(pair(_request(players, round_number=2)))
    assert failure.diagnostics[0].code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER
    assert failure.diagnostics[0].context["max_supported_rounds"] == 1


def test_round_robin_excludes_ineligible_players_from_schedule_size() -> None:
    players = (
        _player("p1", 1),
        _player("p2", 2),
        _player("p3", 3),
        _player("p4", 4, eligible=False),
    )
    results = [_round_result(players, round_number) for round_number in range(1, 4)]
    assert all(len(result.byes) == 1 for result in results)
    assert all(result.unpaired_players == ("p4",) for result in results)
    assert len({result.byes[0] for result in results}) == 3
    failure = _assert_failure(pair(_request(players, round_number=4)))
    assert failure.diagnostics[0].context["eligible_player_count"] == 3
    assert failure.diagnostics[0].context["max_supported_rounds"] == 3


def test_round_robin_rejects_wrong_options() -> None:
    failure = _assert_failure(
        pair(_request(_players(2), round_number=1, options=SeededRandomOptions()))
    )
    assert {item.code for item in failure.diagnostics} == {DiagnosticCode.INVALID_STRATEGY_OPTIONS}
    assert failure.diagnostics[0].context["expected_options"] == "RoundRobinOptions"
    assert failure.diagnostics[0].context["actual_options"] == "SeededRandomOptions"
