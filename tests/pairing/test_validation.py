from typing import cast

import pytest

from dornkirk.pairing import (
    MANUAL_STRATEGY,
    Diagnostic,
    DiagnosticCode,
    ManualOptions,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerId,
    ResultBoard,
    RulesetRef,
    validate_pairing,
    validate_request,
    validate_result,
)


def _player(player_id: str, display_number: int, *, eligible: bool = True) -> PairingPlayer:
    return PairingPlayer(player_id, display_number, eligible=eligible)


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    round_number: int = 1,
    seed: int | None = None,
) -> PairingRequest:
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=round_number,
        players=players,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(),
        seed=seed,
    )


def _codes(diagnostics: tuple[Diagnostic, ...]) -> set[DiagnosticCode]:
    return {item.code for item in diagnostics}


def test_valid_request_and_result_are_accepted() -> None:
    request = _request(
        (
            _player("p1", 1),
            _player("p2", 2),
            _player("p3", 3),
            _player("p4", 4, eligible=False),
        )
    )
    result = PairingResult(
        boards=(ResultBoard(1, ("p1", "p2"), "p2"),),
        byes=("p3",),
        unpaired_players=("p4",),
    )
    assert validate_request(request) == ()
    assert validate_result(request, result) == ()
    assert validate_pairing(request, result) == ()


def test_request_validation_rejects_invalid_fields() -> None:
    bad_ruleset = PairingRequest(
        ruleset=RulesetRef("", "0.1"),
        division_id="open",
        round_number=1,
        players=(_player("p1", 1),),
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(),
    )
    assert DiagnosticCode.INVALID_RULESET in _codes(validate_request(bad_ruleset))

    bad_division = PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="",
        round_number=1,
        players=(_player("p1", 1),),
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(),
    )
    assert DiagnosticCode.INVALID_DIVISION_ID in _codes(validate_request(bad_division))

    bad_round = _request((_player("p1", 1),), round_number=0)
    diagnostics = validate_request(bad_round)
    assert _codes(diagnostics) == {DiagnosticCode.INVALID_ROUND_NUMBER}
    assert diagnostics[0].context["round_number"] == 0

    bad_seed = _request((_player("p1", 1),), seed=True)
    assert DiagnosticCode.INVALID_SEED in _codes(validate_request(bad_seed))


def test_request_validation_rejects_bad_and_duplicate_players() -> None:
    request = _request(
        (
            _player("", 1),
            _player("p2", 0),
            _player("p3", 3),
            _player("p3", 4),
        )
    )
    diagnostics = validate_request(request)
    codes = _codes(diagnostics)
    assert DiagnosticCode.INVALID_PLAYER_ID in codes
    assert DiagnosticCode.INVALID_DISPLAY_NUMBER in codes
    duplicate = next(
        item for item in diagnostics if item.code is DiagnosticCode.DUPLICATE_REQUEST_PLAYER
    )
    assert duplicate.context["player_id"] == "p3"
    assert duplicate.context["occurrences"] == 2
    assert duplicate.message


def test_result_validation_rejects_unknown_self_and_duplicate_players() -> None:
    request = _request((_player("p1", 1), _player("p2", 2)))

    unknown = PairingResult(
        boards=(ResultBoard(1, ("p1", "ghost"), "p1"),),
        unpaired_players=("p2",),
    )
    unknown_diagnostic = next(
        item
        for item in validate_result(request, unknown)
        if item.code is DiagnosticCode.UNKNOWN_PLAYER
    )
    assert unknown_diagnostic.context["player_id"] == "ghost"
    assert unknown_diagnostic.context["role"] == "board"
    assert unknown_diagnostic.context["board_number"] == 1

    self_paired = PairingResult(
        boards=(ResultBoard(1, ("p1", "p1"), "p1"),),
        unpaired_players=("p2",),
    )
    self_diagnostic = next(
        item
        for item in validate_result(request, self_paired)
        if item.code is DiagnosticCode.SELF_PAIRING
    )
    assert self_diagnostic.context["player_id"] == "p1"
    assert self_diagnostic.context["board_number"] == 1

    duplicated = PairingResult(
        boards=(
            ResultBoard(1, ("p1", "p2"), "p1"),
            ResultBoard(2, ("p1", "p2"), "p2"),
        )
    )
    assert DiagnosticCode.DUPLICATE_RESULT_PLAYER in _codes(validate_result(request, duplicated))


def test_result_validation_rejects_ineligible_players_and_bad_orientation() -> None:
    request = _request((_player("p1", 1), _player("p2", 2), _player("p3", 3, eligible=False)))

    ineligible = PairingResult(
        boards=(ResultBoard(1, ("p1", "p2"), "p1"),),
        byes=("p3",),
        unpaired_players=(),
    )
    diagnostics = validate_result(request, ineligible)
    ineligible_diag = next(
        item for item in diagnostics if item.code is DiagnosticCode.INELIGIBLE_PLAYER_PAIRED
    )
    assert ineligible_diag.context["player_id"] == "p3"
    assert ineligible_diag.context["role"] == "bye"

    valid_orientation_request = _request((_player("p1", 1), _player("p2", 2), _player("p3", 3)))
    second_player_first = PairingResult(
        boards=(ResultBoard(1, ("p1", "p2"), "p2"),),
        byes=("p3",),
    )
    assert validate_result(valid_orientation_request, second_player_first) == ()

    bad_board = PairingResult(
        boards=(ResultBoard(1, ("p1", "p2"), "ghost"),),
        byes=("p3",),
    )
    orientation_diag = next(
        item
        for item in validate_result(valid_orientation_request, bad_board)
        if item.code is DiagnosticCode.INVALID_FIRST_PLAYER
    )
    assert orientation_diag.context["board_number"] == 1
    assert orientation_diag.context["first_player_id"] == "ghost"
    assert orientation_diag.context["players"] == ("p1", "p2")


def test_result_validation_rejects_bad_board_numbers_and_order() -> None:
    request = _request((_player("p1", 1), _player("p2", 2), _player("p3", 3), _player("p4", 4)))
    zero = PairingResult(
        boards=(
            ResultBoard(0, ("p1", "p2"), "p1"),
            ResultBoard(2, ("p3", "p4"), "p3"),
        )
    )
    assert DiagnosticCode.INVALID_BOARD_NUMBER in _codes(validate_result(request, zero))

    duplicate = PairingResult(
        boards=(
            ResultBoard(1, ("p1", "p2"), "p1"),
            ResultBoard(1, ("p3", "p4"), "p3"),
        )
    )
    assert DiagnosticCode.DUPLICATE_BOARD_NUMBER in _codes(validate_result(request, duplicate))

    out_of_order = PairingResult(
        boards=(
            ResultBoard(2, ("p3", "p4"), "p3"),
            ResultBoard(1, ("p1", "p2"), "p1"),
        )
    )
    order_diag = next(
        item
        for item in validate_result(request, out_of_order)
        if item.code is DiagnosticCode.NON_CANONICAL_BOARD_ORDER
    )
    assert order_diag.context["index"] == 0
    assert order_diag.context["expected_board_number"] == 1
    assert order_diag.context["actual_board_number"] == 2


def test_result_validation_rejects_malformed_board_pair() -> None:
    request = _request((_player("p1", 1), _player("p2", 2)))
    malformed_players = cast(tuple[PlayerId, PlayerId], ("p1",))
    result = PairingResult(
        boards=(ResultBoard(1, malformed_players, "p1"),),
        unpaired_players=("p2",),
    )
    diagnostics = validate_result(request, result)
    assert DiagnosticCode.MALFORMED_BOARD in _codes(diagnostics)
    assert DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED in _codes(diagnostics)


def test_result_validation_checks_bye_parity_and_count() -> None:
    even_request = _request((_player("p1", 1), _player("p2", 2)))
    even_with_bye = PairingResult(
        boards=(),
        byes=("p1",),
        unpaired_players=("p2",),
    )
    diagnostics = validate_result(even_request, even_with_bye)
    bye_diag = next(item for item in diagnostics if item.code is DiagnosticCode.INCORRECT_BYE_COUNT)
    assert bye_diag.context["expected_byes"] == 0
    assert bye_diag.context["actual_byes"] == 1

    odd_request = _request((_player("p1", 1), _player("p2", 2), _player("p3", 3)))
    odd_without_bye = PairingResult(
        boards=(ResultBoard(1, ("p1", "p2"), "p1"),),
        unpaired_players=("p3",),
    )
    odd_diagnostics = validate_result(odd_request, odd_without_bye)
    assert DiagnosticCode.INCORRECT_BYE_COUNT in _codes(odd_diagnostics)
    assert DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED in _codes(odd_diagnostics)


def test_result_validation_requires_explicit_unpaired_players_and_full_coverage() -> None:
    request = _request(
        (
            _player("p1", 1),
            _player("p2", 2),
            _player("p3", 3),
            _player("p4", 4, eligible=False),
        )
    )
    dropped = PairingResult(
        boards=(ResultBoard(1, ("p1", "p2"), "p1"),),
        byes=("p3",),
        unpaired_players=(),
    )
    dropped_diagnostics = validate_result(request, dropped)
    assert DiagnosticCode.UNPAIRED_PLAYERS_MISMATCH in _codes(dropped_diagnostics)
    mismatch = next(
        item
        for item in dropped_diagnostics
        if item.code is DiagnosticCode.UNPAIRED_PLAYERS_MISMATCH
    )
    assert mismatch.context["missing_unpaired"] == ("p4",)

    partial = PairingResult(
        boards=(),
        unpaired_players=("p1", "p2", "p3", "p4"),
    )
    partial_diagnostics = validate_result(request, partial)
    assert DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED in _codes(partial_diagnostics)
    assert DiagnosticCode.INCORRECT_BYE_COUNT in _codes(partial_diagnostics)

    unpaired_also_board = PairingResult(
        boards=(ResultBoard(1, ("p1", "p2"), "p1"),),
        byes=("p3",),
        unpaired_players=("p1", "p4"),
    )
    overlap_diagnostics = validate_result(request, unpaired_also_board)
    assert DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED not in _codes(overlap_diagnostics)
    assert any(
        item.context.get("role") == "unpaired" and item.context.get("player_id") == "p1"
        for item in overlap_diagnostics
    )


def test_validate_pairing_short_circuits_invalid_requests() -> None:
    request = _request((_player("p1", 1), _player("p1", 2)))
    result = PairingResult()
    diagnostics = validate_pairing(request, result)
    assert [item.code for item in diagnostics] == [DiagnosticCode.DUPLICATE_REQUEST_PLAYER]


def test_diagnostic_context_is_immutable_and_structured() -> None:
    diagnostic = Diagnostic(
        code=DiagnosticCode.SELF_PAIRING,
        message="Player p1 cannot be paired with themselves.",
        context={"player_id": "p1", "board_number": 1},
    )
    assert diagnostic.context["player_id"] == "p1"
    with pytest.raises(TypeError):
        diagnostic.context["player_id"] = "p2"  # type: ignore[index]
