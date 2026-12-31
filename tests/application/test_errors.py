from uuid import UUID

import pytest

from dornkirk.application import (
    AmbiguousReferenceError,
    ApplicationError,
    DivisionCandidate,
    InvalidOperationInputError,
    PairingError,
    ReferenceKind,
    ReferenceNotFoundError,
    ReferenceResolutionError,
    UnknownOperationError,
)
from dornkirk.domain import DivisionId, DomainError, InvalidValueError
from dornkirk.pairing import Diagnostic, DiagnosticCode


def test_unknown_operation_error_is_typed_application_error() -> None:
    error = UnknownOperationError("missing_operation")
    assert isinstance(error, ApplicationError)
    assert error.name == "missing_operation"
    assert error.operation == "missing_operation"
    assert "missing_operation" in str(error)


def test_invalid_operation_input_error_carries_operation_and_field() -> None:
    error = InvalidOperationInputError(
        "add_player", "display_number must be positive", field="display_number"
    )
    assert isinstance(error, ApplicationError)
    assert error.operation == "add_player"
    assert error.field == "display_number"
    assert error.message == "display_number must be positive"
    assert "add_player.display_number" in str(error)

    no_field = InvalidOperationInputError("resolve_player", "missing selector")
    assert no_field.field is None
    assert "resolve_player:" in str(no_field)


def test_reference_errors_carry_structured_kind_query_and_candidates() -> None:
    missing = ReferenceNotFoundError(ReferenceKind.DIVISION, "Open")
    assert isinstance(missing, ReferenceResolutionError)
    assert isinstance(missing, ApplicationError)
    assert missing.kind is ReferenceKind.DIVISION
    assert missing.query == "Open"

    candidate = DivisionCandidate(DivisionId(UUID(int=1)), "Open")
    with pytest.raises(ValueError, match="at least one candidate"):
        AmbiguousReferenceError(ReferenceKind.DIVISION, "Open", ())
    ambiguous = AmbiguousReferenceError(ReferenceKind.DIVISION, "Open", (candidate,))
    assert ambiguous.kind is ReferenceKind.DIVISION
    assert ambiguous.query == "Open"
    assert ambiguous.candidates == (candidate,)
    assert "Open" in str(ambiguous)


def test_existing_domain_and_pairing_errors_remain_typed() -> None:
    invalid = InvalidValueError("field", "bad value")
    assert isinstance(invalid, DomainError)
    assert not isinstance(invalid, ApplicationError)
    assert invalid.field == "field"

    pairing = PairingError(
        (
            Diagnostic(
                DiagnosticCode.UNKNOWN_PLAYER,
                "missing player",
                context={"player_id": "p1"},
            ),
        )
    )
    assert isinstance(pairing, ApplicationError)
    assert pairing.diagnostics[0].code is DiagnosticCode.UNKNOWN_PLAYER
    assert "unknown_player" in str(pairing)
