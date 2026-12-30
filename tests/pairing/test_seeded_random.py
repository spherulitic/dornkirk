import random

from dornkirk.pairing import (
    SEEDED_RANDOM_STRATEGY,
    DiagnosticCode,
    ManualOptions,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    ResultBoard,
    RoundRobinOptions,
    RulesetRef,
    SeededRandomOptions,
    pair,
    validate_pairing,
)


def _player(
    player_id: str,
    display_number: int,
    *,
    eligible: bool = True,
    previous_opponents: tuple[str, ...] = (),
) -> PairingPlayer:
    return PairingPlayer(
        player_id=player_id,
        display_number=display_number,
        eligible=eligible,
        history=PlayerHistory(previous_opponents=previous_opponents),
    )


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    seed: int | None = 12345,
    options: ManualOptions | RoundRobinOptions | SeededRandomOptions | None = None,
) -> PairingRequest:
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=1,
        players=players,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=options if options is not None else SeededRandomOptions(),
        seed=seed,
    )


def _players(count: int, *, offset: int = 0) -> tuple[PairingPlayer, ...]:
    return tuple(_player(f"p{index + offset + 1}", index + offset + 1) for index in range(count))


def _assert_failure(outcome: PairingResult | PairingFailure) -> PairingFailure:
    assert isinstance(outcome, PairingFailure)
    assert outcome.diagnostics
    return outcome


def test_seeded_random_requires_explicit_seed() -> None:
    request = _request(_players(4), seed=None)
    failure = _assert_failure(pair(request))
    codes = {item.code for item in failure.diagnostics}
    assert codes == {DiagnosticCode.SEED_REQUIRED}
    diagnostic = failure.diagnostics[0]
    assert diagnostic.context["strategy"] == "seeded_random"
    assert diagnostic.context["version"] == "1"


def test_seeded_random_is_reproducible_for_same_request_and_seed() -> None:
    players = _players(7)
    request = _request(players, seed=2026)
    first = pair(request)
    second = pair(request)
    assert isinstance(first, PairingResult)
    assert first == second
    assert validate_pairing(request, first) == ()


def test_seeded_random_known_answer_regression_odd_field() -> None:
    request = _request(_players(5), seed=2026)
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    assert outcome == PairingResult(
        boards=(
            ResultBoard(number=1, players=("p5", "p3"), first_player_id="p3"),
            ResultBoard(number=2, players=("p2", "p4"), first_player_id="p2"),
        ),
        byes=("p1",),
        unpaired_players=(),
        diagnostics=(),
    )


def test_seeded_random_known_answer_regression_even_field() -> None:
    request = _request(_players(6), seed=2026)
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    assert outcome == PairingResult(
        boards=(
            ResultBoard(number=1, players=("p1", "p6"), first_player_id="p1"),
            ResultBoard(number=2, players=("p5", "p2"), first_player_id="p5"),
            ResultBoard(number=3, players=("p3", "p4"), first_player_id="p4"),
        ),
        byes=(),
        unpaired_players=(),
        diagnostics=(),
    )


def test_seeded_random_seed_is_reduced_modulo_64_bits_with_negative_seeds() -> None:
    players = _players(5)
    base = pair(_request(players, seed=123456789))
    assert isinstance(base, PairingResult)
    assert pair(_request(players, seed=123456789 + 2**64)) == base
    assert pair(_request(players, seed=123456789 - 2**64)) == base

    huge = 10**40 + 7
    assert pair(_request(players, seed=huge)) == pair(_request(players, seed=huge % 2**64))
    assert pair(_request(players, seed=-1)) == pair(_request(players, seed=2**64 - 1))
    assert pair(_request(players, seed=-12345)) == pair(_request(players, seed=2**64 - 12345))


def test_seeded_random_different_seeds_can_change_draw() -> None:
    players = _players(8)
    results: list[PairingResult] = []
    for seed in (1, 2, 3, 4):
        outcome = pair(_request(players, seed=seed))
        assert isinstance(outcome, PairingResult)
        results.append(outcome)
    assert len({result for result in results}) > 1


def test_seeded_random_canonicalizes_input_player_and_history_order() -> None:
    players = (
        _player("p3", 3, previous_opponents=("p2", "p1")),
        _player("p1", 1, previous_opponents=("p3", "p2")),
        _player("p2", 2),
        _player("p4", 4),
        _player("p5", 5),
    )
    reordered = (players[4], players[1], players[3], players[0], players[2])
    first = pair(_request(players, seed=99))
    second = pair(_request(reordered, seed=99))
    assert isinstance(first, PairingResult)
    assert first == second


def test_seeded_random_odd_field_has_one_bye_and_even_field_has_none() -> None:
    odd_request = _request(_players(5), seed=11)
    odd_result = pair(odd_request)
    assert isinstance(odd_result, PairingResult)
    assert len(odd_result.boards) == 2
    assert len(odd_result.byes) == 1
    covered = {player_id for board in odd_result.boards for player_id in board.players} | set(
        odd_result.byes
    )
    assert covered == {f"p{index}" for index in range(1, 6)}
    assert validate_pairing(odd_request, odd_result) == ()

    even_request = _request(_players(6), seed=11)
    even_result = pair(even_request)
    assert isinstance(even_result, PairingResult)
    assert len(even_result.boards) == 3
    assert even_result.byes == ()
    assert validate_pairing(even_request, even_result) == ()


def test_seeded_random_excludes_ineligible_players_from_field_parity() -> None:
    players = (
        _player("p1", 1),
        _player("p2", 2),
        _player("p3", 3),
        _player("p4", 4, eligible=False),
        _player("p5", 5, eligible=False),
    )
    request = _request(players, seed=7)
    result = pair(request)
    assert isinstance(result, PairingResult)
    assert len(result.boards) == 1
    assert len(result.byes) == 1
    assert result.unpaired_players == ("p4", "p5")
    assert validate_pairing(request, result) == ()


def test_seeded_random_board_numbering_and_orientation_are_deterministic() -> None:
    request = _request(_players(6), seed=31415)
    first = pair(request)
    second = pair(request)
    assert isinstance(first, PairingResult)
    assert first == second
    assert [board.number for board in first.boards] == [1, 2, 3]
    for board in first.boards:
        assert board.first_player_id in board.players


def test_seeded_random_does_not_touch_global_random_state() -> None:
    players = _players(6)
    seed = 77
    expected = pair(_request(players, seed=seed))
    random.seed(123)
    random.random()
    state_before = random.getstate()
    actual = pair(_request(players, seed=seed))
    state_after = random.getstate()
    assert actual == expected
    assert state_after == state_before


def test_seeded_random_small_and_zero_fields() -> None:
    empty_request = _request((), seed=5)
    empty = pair(empty_request)
    assert isinstance(empty, PairingResult)
    assert empty.boards == ()
    assert empty.byes == ()
    assert validate_pairing(empty_request, empty) == ()

    one_request = _request((_player("p1", 1),), seed=5)
    one = pair(one_request)
    assert isinstance(one, PairingResult)
    assert one.boards == ()
    assert one.byes == ("p1",)
    assert validate_pairing(one_request, one) == ()

    two_request = _request((_player("p1", 1), _player("p2", 2)), seed=5)
    two = pair(two_request)
    assert isinstance(two, PairingResult)
    assert len(two.boards) == 1
    assert two.byes == ()
    assert validate_pairing(two_request, two) == ()


def test_seeded_random_rejects_wrong_options() -> None:
    failure = _assert_failure(pair(_request(_players(2), options=ManualOptions())))
    assert {item.code for item in failure.diagnostics} == {DiagnosticCode.INVALID_STRATEGY_OPTIONS}
    assert failure.diagnostics[0].context["expected_options"] == "SeededRandomOptions"
    assert failure.diagnostics[0].context["actual_options"] == "ManualOptions"
