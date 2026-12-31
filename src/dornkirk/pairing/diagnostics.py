"""Structured, immutable pairing diagnostics."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType


class DiagnosticCode(StrEnum):
    """Stable machine-readable codes attached to pairing diagnostics."""

    INVALID_DIVISION_ID = "invalid_division_id"
    INVALID_RULESET = "invalid_ruleset"
    INVALID_ROUND_NUMBER = "invalid_round_number"
    INVALID_AS_OF_ROUND = "invalid_as_of_round"
    INVALID_SEED = "invalid_seed"
    INVALID_PLAYER_ID = "invalid_player_id"
    INVALID_DISPLAY_NUMBER = "invalid_display_number"
    DUPLICATE_REQUEST_PLAYER = "duplicate_request_player"

    UNSUPPORTED_STRATEGY = "unsupported_strategy"
    UNSUPPORTED_STRATEGY_VERSION = "unsupported_strategy_version"
    INVALID_STRATEGY_OPTIONS = "invalid_strategy_options"
    SEED_REQUIRED = "seed_required"
    AS_OF_ROUND_REQUIRED = "as_of_round_required"
    UNSUPPORTED_ROUND_NUMBER = "unsupported_round_number"
    QUARTILE_BLOCK_CONTINUITY = "quartile_block_continuity"
    NO_LEGAL_DRAW = "no_legal_draw"

    MALFORMED_BOARD = "malformed_board"
    INVALID_BOARD_NUMBER = "invalid_board_number"
    DUPLICATE_BOARD_NUMBER = "duplicate_board_number"
    NON_CANONICAL_BOARD_ORDER = "non_canonical_board_order"
    SELF_PAIRING = "self_pairing"
    UNKNOWN_PLAYER = "unknown_player"
    DUPLICATE_RESULT_PLAYER = "duplicate_result_player"
    INELIGIBLE_PLAYER_PAIRED = "ineligible_player_paired"
    INVALID_FIRST_PLAYER = "invalid_first_player"
    INCORRECT_BYE_COUNT = "incorrect_bye_count"
    ELIGIBLE_PLAYER_UNPAIRED = "eligible_player_unpaired"
    UNPAIRED_PLAYERS_MISMATCH = "unpaired_players_mismatch"


type DiagnosticValue = str | int | bool | tuple[str, ...] | None


def _empty_context() -> Mapping[str, DiagnosticValue]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One structured explanation of a pairing failure.

    ``code`` is a stable machine-readable ``DiagnosticCode``. ``message`` is a
    human-readable summary, and ``context`` carries structured values (player
    IDs, board numbers, counts, and so on) so a caller or front end can explain
    the failure without parsing prose.
    """

    code: DiagnosticCode
    message: str
    context: Mapping[str, DiagnosticValue] = field(default_factory=_empty_context)

    def __post_init__(self) -> None:
        object.__setattr__(self, "context", MappingProxyType(dict(self.context)))


def diagnostic(
    code: DiagnosticCode,
    message: str,
    **context: DiagnosticValue,
) -> Diagnostic:
    """Build a diagnostic with structured context in a compact way."""

    return Diagnostic(code=code, message=message, context=context)
