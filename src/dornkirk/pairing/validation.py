"""Shared validation of pairing requests and results against hard invariants."""

from collections import Counter

from dornkirk.pairing.diagnostics import Diagnostic, DiagnosticCode, diagnostic
from dornkirk.pairing.models import (
    PairingRequest,
    PairingResult,
    QuartileOptions,
    SwissOptions,
)


def _is_positive_int(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value > 0


def _is_int_not_bool(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int)


def _is_non_negative_int(value: object) -> bool:
    return _is_int_not_bool(value) and isinstance(value, int) and value >= 0


def swiss_option_diagnostics(
    request: PairingRequest,
    options: SwissOptions,
) -> tuple[Diagnostic, ...]:
    """Validate typed Swiss option values and report structured diagnostics."""

    if _is_non_negative_int(options.allowed_repeats):
        return ()
    value = options.allowed_repeats
    return (
        diagnostic(
            DiagnosticCode.INVALID_STRATEGY_OPTIONS,
            "Swiss option allowed_repeats must be a non-negative integer "
            "(booleans are not allowed).",
            strategy=request.strategy.identifier,
            version=request.strategy.version,
            option="allowed_repeats",
            value=_number_context(value),
            actual_type=type(value).__name__,
            expected="non-negative integer",
        ),
    )


def quartile_option_diagnostics(
    request: PairingRequest,
    options: QuartileOptions,
) -> tuple[Diagnostic, ...]:
    """Validate typed Quartile option values and block continuation rounds."""

    diagnostics: list[Diagnostic] = []
    value = options.block_start_round
    if value is not None and not _is_positive_int(value):
        diagnostics.append(
            diagnostic(
                DiagnosticCode.INVALID_STRATEGY_OPTIONS,
                "Quartile option block_start_round must be a positive integer "
                "or None (booleans are not allowed).",
                strategy=request.strategy.identifier,
                version=request.strategy.version,
                option="block_start_round",
                value=_number_context(value),
                actual_type=type(value).__name__,
                expected="positive integer or None",
            )
        )
        return tuple(diagnostics)

    if not _is_positive_int(request.round_number):
        return tuple(diagnostics)

    block_start = request.round_number if value is None else value
    assert isinstance(block_start, int)
    if request.round_number < block_start or request.round_number > block_start + 2:
        diagnostics.append(
            diagnostic(
                DiagnosticCode.UNSUPPORTED_ROUND_NUMBER,
                f"Round {request.round_number} is outside the Quartile three-round "
                f"block starting at round {block_start} (rounds {block_start}, "
                f"{block_start + 1}, {block_start + 2}).",
                strategy=request.strategy.identifier,
                version=request.strategy.version,
                round_number=request.round_number,
                block_start_round=block_start,
                block_end_round=block_start + 2,
                allowed_rounds=tuple(
                    str(round_number) for round_number in range(block_start, block_start + 3)
                ),
            )
        )
    return tuple(diagnostics)


def _nonempty_str(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _text(value: object) -> str:
    return value if isinstance(value, str) else str(value)


def _number_context(value: object) -> int | str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return value
    return str(value)


def validate_request(request: PairingRequest) -> tuple[Diagnostic, ...]:
    """Validate request-level hard invariants.

    Checks required identity fields, positive round number, non-negative
    as-of snapshot round when present, integer seed when present, non-empty
    player IDs, positive display numbers, and unique player IDs. An empty
    diagnostic tuple means the request is valid.
    """

    diagnostics: list[Diagnostic] = []

    if not _nonempty_str(request.ruleset.identifier) or not _nonempty_str(request.ruleset.version):
        diagnostics.append(
            diagnostic(
                DiagnosticCode.INVALID_RULESET,
                "Ruleset identifier and version must be non-empty strings.",
                identifier=_text(request.ruleset.identifier),
                version=_text(request.ruleset.version),
            )
        )

    if not _nonempty_str(request.division_id):
        diagnostics.append(
            diagnostic(
                DiagnosticCode.INVALID_DIVISION_ID,
                "Division identifier must be a non-empty string.",
                division_id=_text(request.division_id),
            )
        )

    if not _is_positive_int(request.round_number):
        diagnostics.append(
            diagnostic(
                DiagnosticCode.INVALID_ROUND_NUMBER,
                "Round number must be a positive integer.",
                round_number=_number_context(request.round_number),
            )
        )

    if request.seed is not None and not _is_int_not_bool(request.seed):
        diagnostics.append(
            diagnostic(
                DiagnosticCode.INVALID_SEED,
                "Seed must be an integer or None.",
                seed=_number_context(request.seed),
            )
        )

    if request.as_of_round is not None and (
        not _is_int_not_bool(request.as_of_round) or request.as_of_round < 0
    ):
        diagnostics.append(
            diagnostic(
                DiagnosticCode.INVALID_AS_OF_ROUND,
                "As-of round must be a non-negative integer or None.",
                as_of_round=_number_context(request.as_of_round),
            )
        )

    if isinstance(request.options, SwissOptions):
        diagnostics.extend(swiss_option_diagnostics(request, request.options))
    if isinstance(request.options, QuartileOptions):
        diagnostics.extend(quartile_option_diagnostics(request, request.options))

    player_ids: list[str] = []
    for player in request.players:
        player_id = _text(player.player_id)
        if not _nonempty_str(player.player_id):
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.INVALID_PLAYER_ID,
                    "Player identifier must be a non-empty string.",
                    player_id=player_id,
                )
            )
        if not _is_positive_int(player.display_number):
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.INVALID_DISPLAY_NUMBER,
                    "Player display number must be a positive integer.",
                    player_id=player_id,
                    display_number=_number_context(player.display_number),
                )
            )
        player_ids.append(player_id)

    counts = Counter(player_ids)
    for player_id in sorted(player_id for player_id, count in counts.items() if count > 1):
        diagnostics.append(
            diagnostic(
                DiagnosticCode.DUPLICATE_REQUEST_PLAYER,
                f"Player {player_id} appears more than once in the request.",
                player_id=player_id,
                occurrences=counts[player_id],
            )
        )

    return tuple(diagnostics)


def validate_result(request: PairingRequest, result: PairingResult) -> tuple[Diagnostic, ...]:
    """Validate a pairing result against a request's hard invariants.

    The request is expected to have passed ``validate_request``. Checks board
    numbering and canonical board ordering, pair shape, self-pairings, known and
    eligible players, duplicate appearances, first-player orientation, bye
    parity and count, complete coverage of eligible players, exclusion of
    ineligible players, and explicit unpaired reporting.
    """

    diagnostics: list[Diagnostic] = []
    players_by_id = {player.player_id: player for player in request.players}
    eligible_ids = {player.player_id for player in request.players if bool(player.eligible)}
    all_ids = set(players_by_id)

    # Board numbers: positive, unique, and canonically 1..N in tuple order.
    seen_board_numbers: set[int] = set()
    board_numbers_valid = True
    for board in result.boards:
        board_number = _number_context(board.number)
        if not _is_positive_int(board.number):
            board_numbers_valid = False
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.INVALID_BOARD_NUMBER,
                    "Board number must be a positive integer.",
                    board_number=board_number,
                )
            )
            continue
        assert isinstance(board.number, int)
        if board.number in seen_board_numbers:
            board_numbers_valid = False
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.DUPLICATE_BOARD_NUMBER,
                    f"Board number {board.number} appears more than once.",
                    board_number=board.number,
                )
            )
        seen_board_numbers.add(board.number)

    if board_numbers_valid and len(seen_board_numbers) == len(result.boards):
        for index, board in enumerate(result.boards):
            expected_number = index + 1
            if board.number != expected_number:
                diagnostics.append(
                    diagnostic(
                        DiagnosticCode.NON_CANONICAL_BOARD_ORDER,
                        "Boards must be ordered and numbered consecutively from 1.",
                        index=index,
                        expected_board_number=expected_number,
                        actual_board_number=board.number,
                    )
                )
                break

    assigned: set[str] = set()

    for board in result.boards:
        board_number = _number_context(board.number)
        raw_players: object = board.players
        if not isinstance(raw_players, (tuple, list)) or len(raw_players) != 2:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.MALFORMED_BOARD,
                    "Each board must contain exactly two players.",
                    board_number=board_number,
                )
            )
            continue

        players = (_text(raw_players[0]), _text(raw_players[1]))
        player_1, player_2 = players

        if player_1 == player_2:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.SELF_PAIRING,
                    f"Player {player_1} cannot be paired with themselves.",
                    player_id=player_1,
                    board_number=board_number,
                )
            )

        for index, player_id in enumerate(players):
            if player_id not in players_by_id:
                diagnostics.append(
                    diagnostic(
                        DiagnosticCode.UNKNOWN_PLAYER,
                        f"Player {player_id} is not present in the request.",
                        player_id=player_id,
                        role="board",
                        board_number=board_number,
                    )
                )
            elif not bool(players_by_id[player_id].eligible):
                diagnostics.append(
                    diagnostic(
                        DiagnosticCode.INELIGIBLE_PLAYER_PAIRED,
                        f"Ineligible player {player_id} cannot appear on a board.",
                        player_id=player_id,
                        role="board",
                        board_number=board_number,
                    )
                )

            if index == 1 and player_1 == player_2:
                continue
            if player_id in assigned:
                diagnostics.append(
                    diagnostic(
                        DiagnosticCode.DUPLICATE_RESULT_PLAYER,
                        f"Player {player_id} appears more than once in the result.",
                        player_id=player_id,
                        role="board",
                        board_number=board_number,
                    )
                )
            else:
                assigned.add(player_id)

        first_player_id = _text(board.first_player_id)
        if first_player_id not in players:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.INVALID_FIRST_PLAYER,
                    "First player must be one of the two players on the board.",
                    board_number=board_number,
                    first_player_id=first_player_id,
                    players=players,
                )
            )

    for raw_bye in result.byes:
        player_id = _text(raw_bye)
        if player_id not in players_by_id:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.UNKNOWN_PLAYER,
                    f"Player {player_id} is not present in the request.",
                    player_id=player_id,
                    role="bye",
                )
            )
        elif not bool(players_by_id[player_id].eligible):
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.INELIGIBLE_PLAYER_PAIRED,
                    f"Ineligible player {player_id} cannot receive a bye.",
                    player_id=player_id,
                    role="bye",
                )
            )
        if player_id in assigned:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.DUPLICATE_RESULT_PLAYER,
                    f"Player {player_id} appears more than once in the result.",
                    player_id=player_id,
                    role="bye",
                )
            )
        else:
            assigned.add(player_id)

    expected_byes = len(eligible_ids) % 2
    actual_byes = len(result.byes)
    if actual_byes != expected_byes:
        diagnostics.append(
            diagnostic(
                DiagnosticCode.INCORRECT_BYE_COUNT,
                f"Expected {expected_byes} bye(s) for {len(eligible_ids)} eligible "
                f"player(s), got {actual_byes}.",
                expected_byes=expected_byes,
                actual_byes=actual_byes,
                eligible_player_count=len(eligible_ids),
            )
        )

    for player in sorted(request.players, key=lambda item: (item.display_number, item.player_id)):
        if bool(player.eligible) and player.player_id not in assigned:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED,
                    f"Eligible player {player.player_id} is not paired or given a bye.",
                    player_id=player.player_id,
                )
            )

    listed_unpaired: list[str] = []
    seen_unpaired: set[str] = set()
    for raw_unpaired in result.unpaired_players:
        player_id = _text(raw_unpaired)
        if player_id in seen_unpaired:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.DUPLICATE_RESULT_PLAYER,
                    f"Player {player_id} appears more than once in unpaired players.",
                    player_id=player_id,
                    role="unpaired",
                )
            )
            continue
        seen_unpaired.add(player_id)
        listed_unpaired.append(player_id)
        if player_id not in players_by_id:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.UNKNOWN_PLAYER,
                    f"Player {player_id} is not present in the request.",
                    player_id=player_id,
                    role="unpaired",
                )
            )
        elif player_id in assigned:
            diagnostics.append(
                diagnostic(
                    DiagnosticCode.DUPLICATE_RESULT_PLAYER,
                    f"Player {player_id} is listed as unpaired but also appears in the draw.",
                    player_id=player_id,
                    role="unpaired",
                )
            )

    expected_unpaired = all_ids - assigned
    listed_known_unpaired = {player_id for player_id in listed_unpaired if player_id in all_ids}
    if listed_known_unpaired != expected_unpaired:
        missing = tuple(sorted(expected_unpaired - listed_known_unpaired))
        extra = tuple(sorted(listed_known_unpaired - expected_unpaired))
        diagnostics.append(
            diagnostic(
                DiagnosticCode.UNPAIRED_PLAYERS_MISMATCH,
                "Result unpaired players must exactly list request players not in the draw.",
                expected_unpaired=tuple(sorted(expected_unpaired)),
                actual_unpaired=tuple(sorted(listed_known_unpaired)),
                missing_unpaired=missing,
                extra_unpaired=extra,
            )
        )

    return tuple(diagnostics)


def validate_pairing(request: PairingRequest, result: PairingResult) -> tuple[Diagnostic, ...]:
    """Validate a request and its result together.

    If the request itself is invalid, only request diagnostics are returned
    because result checks are not meaningful against malformed request data.
    """

    request_diagnostics = validate_request(request)
    if request_diagnostics:
        return request_diagnostics
    return validate_result(request, result)
