"""Registry-backed preview, plan application, and side-effect-free query dispatch.

``OperationDispatcher`` is the public execution surface built on the E6.1 registry.
Callers pass a stable registry operation name and its typed input dataclass:

* :meth:`OperationDispatcher.preview` plans a mutation purely and returns an immutable
  :class:`~dornkirk.application.planning.MutationPlan` without writing, auditing, or
  reading the clock.
* :meth:`OperationDispatcher.apply` commits a previously previewed plan only if the
  repository still matches its base state; otherwise it raises ``StaleStateError`` (or
  ``TournamentAlreadyExistsError`` for an initial create) without writing or reading the
  clock.
* :meth:`OperationDispatcher.query` dispatches a registered query and returns the same
  result as the corresponding direct service query method without side effects.

Wrong operation names raise ``UnknownOperationError``. Wrong or malformed input
contracts raise ``InvalidOperationInputError``; domain/lifecycle, repository, and
``PairingError`` failures raised by planning propagate unchanged.
"""

import dataclasses
import datetime
import enum
import sys
import types
import typing
import uuid
from collections.abc import Mapping as MappingABC

from dornkirk.application.audit import AuditDetails, AuditEntry, RequestContext
from dornkirk.application.errors import InvalidOperationInputError, UnknownOperationError
from dornkirk.application.plan import TournamentPlanView
from dornkirk.application.planning import MutationPlan
from dornkirk.application.registry import (
    AuditHistoryInput,
    GetDivisionRoundsInput,
    GetDivisionStandingsInput,
    GetRoundInput,
    GetTournamentInput,
    GetTournamentPlanInput,
    OperationEntry,
    get_operation,
)
from dornkirk.application.service import TournamentService
from dornkirk.domain import Round, Tournament
from dornkirk.rules import DivisionStandings

type QueryResult = (
    Tournament
    | Round
    | tuple[Round, ...]
    | DivisionStandings
    | tuple[AuditEntry, ...]
    | TournamentPlanView
)

_MISSING = object()


class _Mismatch(Exception):
    def __init__(self, expected: str, path: str) -> None:
        self.expected = expected
        self.path = path
        super().__init__(expected)


def _expected(annotation: object) -> str:
    if isinstance(annotation, type):
        return annotation.__name__
    return str(annotation)


def _type_hints(cls: type[object]) -> dict[str, object]:
    module = sys.modules.get(cls.__module__)
    globalns: dict[str, object] = dict(vars(module)) if module is not None else {}
    try:
        return typing.get_type_hints(cls, globalns=globalns)
    except NameError:
        fallback: dict[str, object] = {}
        for module_name in ("dornkirk.domain", "dornkirk.pairing", "dornkirk.application"):
            try:
                module_ns = dict(vars(sys.modules[module_name]))
            except KeyError:
                continue
            for name, value in module_ns.items():
                fallback.setdefault(name, value)
        return typing.get_type_hints(cls, globalns=globalns, localns=fallback)


def _child_path(parent: str, name: str) -> str:
    return name if not parent else f"{parent}.{name}"


def _index_path(parent: str, index: int) -> str:
    return f"{parent}[{index}]"


def _validate_value(
    path: str,
    value: object,
    annotation: object,
    alias_names: dict[str, object] | None = None,
) -> None:
    if isinstance(annotation, str):
        if alias_names is None or annotation not in alias_names:
            raise _Mismatch(annotation, path)
        _validate_value(path, value, alias_names[annotation], alias_names)
        return
    if isinstance(annotation, typing.TypeAliasType):
        names = {} if alias_names is None else alias_names
        previous = names.get(annotation.__name__, _MISSING)
        names[annotation.__name__] = annotation
        try:
            _validate_value(path, value, annotation.__value__, names)
        finally:
            if previous is _MISSING:
                names.pop(annotation.__name__, None)
            else:
                names[annotation.__name__] = previous
        return
    if annotation is None or annotation is type(None):
        if value is not None:
            raise _Mismatch("None", path)
        return
    if annotation is typing.Any or annotation is object:
        return

    origin = typing.get_origin(annotation)
    if origin is not None:
        args = typing.get_args(annotation)
        if origin is types.UnionType or origin is typing.Union:
            for branch in args:
                try:
                    _validate_value(path, value, branch, alias_names)
                except _Mismatch:
                    continue
                return
            expected = " or ".join(_expected(branch) for branch in args)
            raise _Mismatch(expected, path)
        if origin is typing.Literal:
            if value not in args:
                raise _Mismatch(str(args), path)
            return
        if origin is tuple:
            if not isinstance(value, tuple):
                raise _Mismatch("tuple", path)
            if not args:
                return
            if len(args) == 2 and args[1] is Ellipsis:
                for index, item in enumerate(value):
                    _validate_value(_index_path(path, index), item, args[0], alias_names)
                return
            if len(value) != len(args):
                raise _Mismatch(f"tuple of length {len(args)}", path)
            for index, (item, item_annotation) in enumerate(zip(value, args, strict=True)):
                _validate_value(_index_path(path, index), item, item_annotation, alias_names)
            return
        if origin in (list, typing.Sequence):
            if not isinstance(value, list):
                raise _Mismatch("list", path)
            if args:
                for index, item in enumerate(value):
                    _validate_value(_index_path(path, index), item, args[0], alias_names)
            return
        if origin in (dict, MappingABC):
            if not isinstance(value, MappingABC):
                raise _Mismatch("mapping", path)
            if not args:
                return
            key_type, value_type = args[0], args[1]
            if key_type is not str:
                raise _Mismatch("mapping with string keys", path)
            for key, item in value.items():
                if not isinstance(key, str):
                    raise _Mismatch("str", path)
                _validate_value(_child_path(path, key), item, value_type, alias_names)
            return
        raise _Mismatch(_expected(annotation), path)

    if not isinstance(annotation, type):
        raise _Mismatch(_expected(annotation), path)

    if annotation is bool:
        if not isinstance(value, bool):
            raise _Mismatch("bool", path)
        return
    if annotation is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise _Mismatch("int", path)
        return
    if annotation is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _Mismatch("float", path)
        return
    if annotation is str:
        if not isinstance(value, str):
            raise _Mismatch("str", path)
        return
    if annotation is uuid.UUID:
        if not isinstance(value, uuid.UUID):
            raise _Mismatch("UUID", path)
        return
    if annotation is datetime.datetime:
        if not isinstance(value, datetime.datetime):
            raise _Mismatch("datetime", path)
        return
    if annotation is bytes:
        if not isinstance(value, bytes):
            raise _Mismatch("bytes", path)
        return
    if issubclass(annotation, enum.Enum):
        if not isinstance(value, annotation):
            raise _Mismatch(annotation.__name__, path)
        return
    if dataclasses.is_dataclass(annotation):
        if not isinstance(value, annotation):
            raise _Mismatch(annotation.__name__, path)
        hints = _type_hints(annotation)
        for field in dataclasses.fields(annotation):
            hint = hints.get(field.name, _MISSING)
            if hint is _MISSING:
                raise _Mismatch(f"{annotation.__name__}.{field.name}", path)
            _validate_value(
                _child_path(path, field.name),
                getattr(value, field.name),
                hint,
                alias_names,
            )
        return
    raise _Mismatch(annotation.__name__, path)


def validate_operation_input(entry: OperationEntry, arguments: object) -> object:
    """Validate that ``arguments`` is a well-formed instance of the entry's input contract."""
    if not isinstance(arguments, entry.input_type):
        raise InvalidOperationInputError(
            entry.name,
            f"expected {entry.input_type.__name__}, got {type(arguments).__name__}",
        )
    try:
        _validate_value("", arguments, entry.input_type)
    except _Mismatch as error:
        raise InvalidOperationInputError(
            entry.name,
            f"expected {error.expected}",
            field=error.path or None,
        ) from None
    return arguments


class OperationDispatcher:
    """Registry-driven public execution, preview, and query API for one service."""

    def __init__(self, service: TournamentService) -> None:
        self._service = service

    def preview(self, operation: str, arguments: object) -> MutationPlan:
        """Purely preview a registered mutation and return its immutable plan.

        Does not write the repository or audit history, increment state versions, or
        read the clock. New identifiers are allocated during planning and captured in
        the returned plan so applying it reuses those exact IDs.
        """
        entry = get_operation(operation)
        if not entry.is_mutation:
            raise InvalidOperationInputError(
                entry.name, f"operation {entry.name!r} is a query, not a mutation"
            )
        validated = validate_operation_input(entry, arguments)
        return self._service._plan_for(entry.name, validated)

    def preview_against(
        self,
        operation: str,
        arguments: object,
        *,
        base: Tournament | None,
    ) -> MutationPlan:
        """Purely preview a mutation against an explicit base snapshot.

        This is the sequential-planning building block used by proposal groups:
        the supplied snapshot may be the projected target of a prior accepted
        operation rather than the repository's current state. It has the same
        validation and zero-side-effect guarantees as :meth:`preview`.
        """
        entry = get_operation(operation)
        if not entry.is_mutation:
            raise InvalidOperationInputError(
                entry.name, f"operation {entry.name!r} is a query, not a mutation"
            )
        validated = validate_operation_input(entry, arguments)
        return self._service._plan_against(entry.name, validated, base=base)

    def apply(
        self,
        plan: MutationPlan,
        context: RequestContext,
        *,
        extra_details: AuditDetails = (),
    ) -> Tournament:
        """Commit a previously previewed plan against its captured base state.

        Optional ``extra_details`` append session attribution (for example a proposal
        identity) to the audit entry. Rejects stale plans without writing anything and
        assigns the audit timestamp only at commit.
        """
        if not isinstance(plan, MutationPlan):
            raise InvalidOperationInputError(
                "<plan>", f"expected MutationPlan, got {type(plan).__name__}"
            )
        return self._service._commit_plan(plan, context, extra_details=extra_details)

    def query(self, operation: str, arguments: object) -> QueryResult:
        """Dispatch a registered query without persistence, audit, or clock effects."""
        entry = get_operation(operation)
        if not entry.is_query:
            raise InvalidOperationInputError(
                entry.name, f"operation {entry.name!r} is a mutation, not a query"
            )
        validated = validate_operation_input(entry, arguments)
        return _dispatch_query(self._service, entry.name, validated)


def _dispatch_query(service: TournamentService, operation: str, arguments: object) -> QueryResult:
    match operation:
        case "get_round":
            assert isinstance(arguments, GetRoundInput)
            return service.get_round(arguments.division_id, arguments.round_number)
        case "get_division_rounds":
            assert isinstance(arguments, GetDivisionRoundsInput)
            return service.get_division_rounds(arguments.division_id)
        case "get_division_standings":
            assert isinstance(arguments, GetDivisionStandingsInput)
            return service.get_division_standings(arguments.division_id)
        case "get_tournament":
            assert isinstance(arguments, GetTournamentInput)
            return service.get_tournament()
        case "get_tournament_plan":
            assert isinstance(arguments, GetTournamentPlanInput)
            return service.get_tournament_plan()
        case "audit_history":
            assert isinstance(arguments, AuditHistoryInput)
            return service.audit_history()
        case _:
            raise UnknownOperationError(operation)


__all__ = [
    "OperationDispatcher",
    "QueryResult",
    "validate_operation_input",
]
