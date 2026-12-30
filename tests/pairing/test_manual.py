from dornkirk.pairing import (
    MANUAL_STRATEGY,
    DiagnosticCode,
    ManualBoard,
    ManualOptions,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    RoundRobinOptions,
    RulesetRef,
    pair,
    validate_pairing,
)


def _player(player_id: str, display_number: int, *, eligible: bool = True) -> PairingPlayer:
    return PairingPlayer(player_id, display_number, eligible=eligible)


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    boards: tuple[ManualBoard, ...] = (),
    byes: tuple[str, ...] = (),
    options: ManualOptions | RoundRobinOptions | None = None,
) -> PairingRequest:
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=1,
        players=players,
        strategy=MANUAL_STRATEGY,
        options=options if options is not None else ManualOptions(boards=boards, byes=byes),
    )


def _assert_failure(outcome: PairingResult | PairingFailure) -> PairingFailure:
    assert isinstance(outcome, PairingFailure)
    assert outcome.diagnostics
    return outcome


def test_manual_valid_even_draw_preserves_explicit_order_and_orientation() -> None:
    players = (
        _player("p1", 1),
        _player("p2", 2),
        _player("p3", 3),
        _player("p4", 4),
    )
    request = _request(
        players,
        boards=(
            ManualBoard(("p4", "p1"), "p1"),
            ManualBoard(("p2", "p3"), "p2"),
        ),
    )
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    assert validate_pairing(request, outcome) == ()
    assert outcome.boards[0].number == 1
    assert outcome.boards[0].players == ("p4", "p1")
    assert outcome.boards[0].first_player_id == "p1"
    assert outcome.boards[1].number == 2
    assert outcome.boards[1].players == ("p2", "p3")
    assert outcome.boards[1].first_player_id == "p2"
    assert outcome.byes == ()
    assert outcome.unpaired_players == ()


def test_manual_board_tuple_order_defines_board_numbers() -> None:
    players = (
        _player("p1", 1),
        _player("p2", 2),
        _player("p3", 3),
        _player("p4", 4),
    )
    first_board = ManualBoard(("p1", "p2"), "p1")
    second_board = ManualBoard(("p3", "p4"), "p4")
    forward = pair(_request(players, boards=(first_board, second_board)))
    reverse = pair(_request(players, boards=(second_board, first_board)))
    assert isinstance(forward, PairingResult)
    assert isinstance(reverse, PairingResult)
    assert [board.players for board in forward.boards] == [("p1", "p2"), ("p3", "p4")]
    assert [board.players for board in reverse.boards] == [("p3", "p4"), ("p1", "p2")]
    assert reverse.boards[0].first_player_id == "p4"


def test_manual_valid_odd_draw_with_bye_and_ineligible_player() -> None:
    players = (
        _player("p1", 1),
        _player("p2", 2),
        _player("p3", 3),
        _player("p4", 4, eligible=False),
    )
    request = _request(
        players,
        boards=(ManualBoard(("p1", "p3"), "p3"),),
        byes=("p2",),
    )
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    assert validate_pairing(request, outcome) == ()
    assert outcome.boards[0].players == ("p1", "p3")
    assert outcome.boards[0].first_player_id == "p3"
    assert outcome.byes == ("p2",)
    assert outcome.unpaired_players == ("p4",)


def test_manual_zero_field_complete_empty_draw_is_valid() -> None:
    request = _request(())
    outcome = pair(request)
    assert isinstance(outcome, PairingResult)
    assert outcome.boards == ()
    assert outcome.byes == ()
    assert outcome.unpaired_players == ()
    assert validate_pairing(request, outcome) == ()


def test_manual_rejects_partial_or_missing_player_draw() -> None:
    players = (_player("p1", 1), _player("p2", 2), _player("p3", 3))
    missing = _assert_failure(pair(_request(players, boards=(ManualBoard(("p1", "p2"), "p1"),))))
    codes = {item.code for item in missing.diagnostics}
    assert DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED in codes
    assert DiagnosticCode.INCORRECT_BYE_COUNT in codes

    partial_board = _assert_failure(
        pair(
            _request(
                (_player("p1", 1), _player("p2", 2)),
                boards=(ManualBoard(("p1", "p2"), "p1"),),
                byes=("p1",),
            )
        )
    )
    assert DiagnosticCode.DUPLICATE_RESULT_PLAYER in {
        item.code for item in partial_board.diagnostics
    }


def test_manual_rejects_extra_unknown_player() -> None:
    request = _request(
        (_player("p1", 1), _player("p2", 2)),
        boards=(ManualBoard(("p1", "ghost"), "p1"),),
    )
    failure = _assert_failure(pair(request))
    assert DiagnosticCode.UNKNOWN_PLAYER in {item.code for item in failure.diagnostics}
    assert DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED in {item.code for item in failure.diagnostics}


def test_manual_rejects_duplicate_player_even_with_complete_shape() -> None:
    request = _request(
        (_player("p1", 1), _player("p2", 2), _player("p3", 3)),
        boards=(
            ManualBoard(("p1", "p2"), "p1"),
            ManualBoard(("p1", "p3"), "p1"),
        ),
    )
    failure = _assert_failure(pair(request))
    assert DiagnosticCode.DUPLICATE_RESULT_PLAYER in {item.code for item in failure.diagnostics}


def test_manual_rejects_self_pairing_and_ineligible_player() -> None:
    self_request = _request(
        (_player("p1", 1), _player("p2", 2)),
        boards=(ManualBoard(("p1", "p1"), "p1"),),
    )
    self_failure = _assert_failure(pair(self_request))
    assert DiagnosticCode.SELF_PAIRING in {item.code for item in self_failure.diagnostics}

    ineligible_request = _request(
        (
            _player("p1", 1),
            _player("p2", 2),
            _player("p3", 3, eligible=False),
            _player("p4", 4),
        ),
        boards=(
            ManualBoard(("p1", "p2"), "p1"),
            ManualBoard(("p3", "p4"), "p3"),
        ),
    )
    ineligible_failure = _assert_failure(pair(ineligible_request))
    assert DiagnosticCode.INELIGIBLE_PLAYER_PAIRED in {
        item.code for item in ineligible_failure.diagnostics
    }


def test_manual_rejects_malformed_orientation() -> None:
    request = _request(
        (_player("p1", 1), _player("p2", 2)),
        boards=(ManualBoard(("p1", "p2"), "p3"),),
    )
    failure = _assert_failure(pair(request))
    orientation = next(
        item for item in failure.diagnostics if item.code is DiagnosticCode.INVALID_FIRST_PLAYER
    )
    assert orientation.context["board_number"] == 1
    assert orientation.context["first_player_id"] == "p3"
    assert orientation.context["players"] == ("p1", "p2")


def test_manual_rejects_wrong_byes() -> None:
    even_request = _request(
        (_player("p1", 1), _player("p2", 2)),
        byes=("p1",),
    )
    even_failure = _assert_failure(pair(even_request))
    assert DiagnosticCode.INCORRECT_BYE_COUNT in {item.code for item in even_failure.diagnostics}

    odd_request = _request(
        (_player("p1", 1), _player("p2", 2), _player("p3", 3)),
        boards=(ManualBoard(("p1", "p2"), "p1"),),
        byes=("p3", "p1"),
    )
    odd_failure = _assert_failure(pair(odd_request))
    assert DiagnosticCode.DUPLICATE_RESULT_PLAYER in {item.code for item in odd_failure.diagnostics}


def test_manual_rejects_invalid_request_and_wrong_options() -> None:
    duplicate_request = _request(
        (_player("p1", 1), _player("p1", 2)),
        boards=(ManualBoard(("p1", "p1"), "p1"),),
    )
    duplicate_failure = _assert_failure(pair(duplicate_request))
    assert {item.code for item in duplicate_failure.diagnostics} == {
        DiagnosticCode.DUPLICATE_REQUEST_PLAYER
    }

    wrong_options = _assert_failure(
        pair(_request((_player("p1", 1),), options=RoundRobinOptions()))
    )
    assert {item.code for item in wrong_options.diagnostics} == {
        DiagnosticCode.INVALID_STRATEGY_OPTIONS
    }
    assert wrong_options.diagnostics[0].context["expected_options"] == "ManualOptions"
    assert wrong_options.diagnostics[0].context["actual_options"] == "RoundRobinOptions"
