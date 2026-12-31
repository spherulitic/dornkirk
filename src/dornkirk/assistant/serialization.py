"""Deterministic JSON-compatible conversions for engine results and errors.

All tournament/player/division text is converted as ordinary JSON string data;
nothing here concatenates tool output into instructions or interprets result
text. Mappings use sorted keys, UUID/domain IDs become strings, enums become
their values, dataclasses become sorted-key objects, and tuples become arrays.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime
import enum
import math
import uuid
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
from typing import Protocol, cast

from dornkirk.application.errors import (
    AmbiguousReferenceError,
    ApplicationError,
    InvalidOperationInputError,
    PairingError,
    ReferenceNotFoundError,
    RepositoryInvariantError,
    StaleProposalError,
    StaleStateError,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    UnknownOperationError,
)
from dornkirk.application.registry import ErrorCategory, get_operation
from dornkirk.application.schemas import JsonObject, JsonValue
from dornkirk.assistant.errors import UnknownToolError
from dornkirk.domain import (
    BoardNotFoundError,
    DivisionId,
    DivisionNotFoundError,
    DomainError,
    PlayerId,
    PlayerNotFoundError,
    RoundNotFoundError,
    TournamentId,
)
from dornkirk.pairing import Diagnostic
from dornkirk.rules import RulesError
from dornkirk.tournament_plan import PlanError


def canonical_json(value: object) -> str:
    """Serialize a JSON-compatible value deterministically and strictly."""
    return json_dumps(value)


def json_dumps(value: object) -> str:
    """Alias for deterministic compact JSON serialization."""
    import json

    return json.dumps(
        to_json_value(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _canonical_key(value: JsonValue) -> str:
    import json

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def to_json_value(value: object) -> JsonValue:
    """Convert supported Python/engine values into deterministic JSON values."""
    if value is None or isinstance(value, (str, bool, int)):
        return cast(JsonValue, value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite floats cannot be serialized as strict JSON")
        return value
    if isinstance(value, enum.Enum):
        return to_json_value(value.value)
    if isinstance(value, (TournamentId, DivisionId, PlayerId, uuid.UUID)):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        result: dict[str, JsonValue] = {}
        for key in sorted(mapping, key=lambda item: str(item)):
            result[str(key)] = to_json_value(mapping[key])
        return result
    if isinstance(value, (list, tuple)):
        return [to_json_value(item) for item in cast("list[object] | tuple[object, ...]", value)]
    if isinstance(value, (set, frozenset, AbstractSet)):
        converted = [to_json_value(item) for item in cast("AbstractSet[object]", value)]
        converted.sort(key=_canonical_key)
        return converted
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        result = {}
        for field in sorted(dataclasses.fields(value), key=lambda item: item.name):
            result[field.name] = to_json_value(getattr(value, field.name))
        return result
    raise TypeError(f"Unsupported tool-result value type: {type(value).__name__}")


def classify_error(error: Exception, operation: str | None = None) -> ErrorCategory:
    """Classify a typed application/domain error into the stable categories."""
    if isinstance(error, (UnknownToolError, UnknownOperationError)):
        return ErrorCategory.UNKNOWN_OPERATION
    if isinstance(error, AmbiguousReferenceError):
        return ErrorCategory.AMBIGUOUS_REFERENCE
    if isinstance(error, ReferenceNotFoundError):
        return ErrorCategory.REFERENCE_NOT_FOUND
    if isinstance(error, InvalidOperationInputError):
        return ErrorCategory.INVALID_INPUT
    if isinstance(error, PairingError):
        return ErrorCategory.PAIRING
    if isinstance(
        error,
        (StaleProposalError, StaleStateError, TournamentAlreadyExistsError),
    ):
        return ErrorCategory.STATE_CONFLICT
    if isinstance(error, RepositoryInvariantError):
        return ErrorCategory.REPOSITORY_INVARIANT
    if isinstance(error, PlanError):
        return ErrorCategory.PLAN
    if isinstance(error, RulesError):
        return ErrorCategory.RULES
    error_operation = operation
    if error_operation is None:
        raw_operation = getattr(error, "operation", None)
        if isinstance(raw_operation, str):
            error_operation = raw_operation
    if error_operation is not None:
        try:
            entry = get_operation(error_operation)
        except UnknownOperationError:
            entry = None
        if entry is not None:
            for shape in entry.error_shapes:
                if isinstance(error, shape.error_type):
                    return shape.category
    if isinstance(
        error,
        (
            TournamentNotFoundError,
            DivisionNotFoundError,
            PlayerNotFoundError,
            RoundNotFoundError,
            BoardNotFoundError,
        ),
    ):
        return ErrorCategory.NOT_FOUND
    if isinstance(error, DomainError):
        return ErrorCategory.DOMAIN_RULE
    if isinstance(error, ApplicationError):
        return ErrorCategory.DOMAIN_RULE
    return ErrorCategory.DOMAIN_RULE


def diagnostic_to_json(diagnostic: Diagnostic) -> JsonObject:
    """Serialize one pairing diagnostic with code/message/context preserved."""
    return {
        "code": diagnostic.code.value,
        "message": diagnostic.message,
        "context": to_json_value(diagnostic.context),
    }


def error_to_json(error: Exception, *, operation: str | None = None) -> JsonObject:
    """Serialize a typed error into deterministic structured diagnostic data."""
    error_operation: str | None = None
    raw_error_operation = getattr(error, "operation", None)
    if isinstance(raw_error_operation, str):
        error_operation = raw_error_operation
    elif operation is not None:
        error_operation = operation
    raw_field = getattr(error, "field", None)
    field = raw_field if isinstance(raw_field, str) else None
    raw_path = getattr(error, "path", None)
    path = raw_path if isinstance(raw_path, str) else None

    context: dict[str, JsonValue] = {}
    raw_vars = getattr(error, "__dict__", {})
    if isinstance(raw_vars, Mapping):
        for key in sorted(str(item) for item in raw_vars):
            if key == "diagnostics":
                continue
            try:
                context[key] = to_json_value(cast("Mapping[str, object]", raw_vars)[key])
            except TypeError:
                context[key] = str(cast("Mapping[str, object]", raw_vars)[key])

    diagnostics: list[JsonValue] = []
    if isinstance(error, PairingError):
        diagnostics = [diagnostic_to_json(item) for item in error.diagnostics]
        context["diagnostic_count"] = len(error.diagnostics)

    result: JsonObject = {
        "type": f"{type(error).__module__}.{type(error).__qualname__}",
        "name": type(error).__name__,
        "category": classify_error(error, operation).value,
        "message": str(error) or type(error).__name__,
        "context": context,
        "diagnostics": diagnostics,
    }
    if error_operation is not None:
        result["operation"] = error_operation
    if field is not None:
        result["field"] = field
    if path is not None:
        result["path"] = path
    return result


class ProposalPreviewLike(Protocol):
    """Structural view of a pending proposal preview without service imports."""

    @property
    def proposal_id(self) -> str: ...

    @property
    def operation(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def arguments(self) -> object: ...

    @property
    def context(self) -> object: ...

    @property
    def confirmation_policy(self) -> object: ...

    @property
    def base_state_version(self) -> int | None: ...

    @property
    def base_tournament_id(self) -> object | None: ...

    @property
    def target_state_version(self) -> int: ...

    @property
    def change_details(self) -> Sequence[tuple[str, object]]: ...


def proposal_preview_to_json(preview: ProposalPreviewLike) -> JsonObject:
    """Serialize a pending proposal identity/status plus its full preview."""
    details: list[JsonValue] = [
        {"key": key, "value": to_json_value(value)} for key, value in preview.change_details
    ]
    policy_value = getattr(preview.confirmation_policy, "value", preview.confirmation_policy)
    if not isinstance(policy_value, str):
        policy_value = str(policy_value)
    preview_payload: JsonObject = {
        "proposal_id": preview.proposal_id,
        "operation": preview.operation,
        "description": preview.description,
        "arguments": to_json_value(preview.arguments),
        "context": to_json_value(preview.context),
        "confirmation_policy": policy_value,
        "base_state_version": preview.base_state_version,
        "base_tournament_id": (
            None if preview.base_tournament_id is None else str(preview.base_tournament_id)
        ),
        "target_state_version": preview.target_state_version,
        "change_details": details,
    }
    return {
        "status": "pending",
        "proposal_id": preview.proposal_id,
        "operation": preview.operation,
        "confirmation_policy": policy_value,
        "preview": preview_payload,
    }


__all__ = [
    "canonical_json",
    "classify_error",
    "diagnostic_to_json",
    "error_to_json",
    "json_dumps",
    "proposal_preview_to_json",
    "to_json_value",
]
