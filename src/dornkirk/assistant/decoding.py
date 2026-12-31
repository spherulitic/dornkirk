"""Schema/type-driven decoding of JSON tool arguments into E6 input contracts.

The decoder walks the same resolved Python annotations used by
``dornkirk.application.schemas``. It handles nested dataclasses, recursive plan
and strategy-option aliases, enums, domain IDs/UUIDs, fixed/variadic tuples,
sequences, string-keyed mappings, unions/optionals, and literal values.

Dataclass ``ClassVar`` discriminators (``kind`` for strategy options and
``mode`` for grouping configurations) are emitted as ``const`` properties in
schemas and accepted (then stripped) by this decoder. Strategy-option unions
also use the sibling ``strategy`` field as context when available. Ambiguous or
under-specified union inputs are rejected rather than guessed.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime
import enum
import json
import types
import typing
import uuid
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
from typing import Any, cast

from dornkirk.application.errors import InvalidOperationInputError
from dornkirk.application.registry import OperationEntry, get_operation
from dornkirk.application.schemas import _resolved_hints
from dornkirk.domain.errors import DomainError, InvalidValueError
from dornkirk.domain.ids import DivisionId, PlayerId, TournamentId
from dornkirk.tournament_plan.errors import PlanError, PlanValidationError

_MISSING = dataclasses.MISSING
_NONE_TYPE = type(None)
_DOMAIN_ID_TYPES: tuple[type[object], ...] = (TournamentId, DivisionId, PlayerId)
_DISCRIMINATOR_NAMES = ("kind", "mode")


def _hints(cls: type[Any]) -> dict[str, object]:
    return _resolved_hints(cls)


def _class_discriminators(cls: type[Any]) -> tuple[tuple[str, str], ...]:
    if not dataclasses.is_dataclass(cls):
        return ()
    hints = _hints(cls)
    result: list[tuple[str, str]] = []
    for name in _DISCRIMINATOR_NAMES:
        hint = hints.get(name)
        if typing.get_origin(hint) is not typing.ClassVar:
            continue
        value = getattr(cls, name, None)
        if isinstance(value, str):
            result.append((name, value))
    return tuple(result)


def _discriminator_map(cls: type[object]) -> dict[str, str]:
    return dict(_class_discriminators(cls))


class _DecodeFailure(Exception):
    def __init__(
        self,
        message: str,
        *,
        path: str,
        kind: str,
        specificity: int,
    ) -> None:
        self.message = message
        self.path = path
        self.kind = kind
        self.specificity = specificity
        super().__init__(message)


def _child_path(path: str, name: str) -> str:
    return name if not path else f"{path}.{name}"


def _index_path(path: str, index: int) -> str:
    return f"{path}[{index}]"


def _join_domain_path(base: str, detail: str) -> str:
    if not detail:
        return base
    if not base:
        return detail
    if detail == base or detail.startswith(base + ".") or detail.startswith(base + "["):
        return detail
    leaf = base.rsplit(".", 1)[-1].split("[", 1)[0]
    if detail == leaf:
        return base
    if detail.startswith(leaf + ".") or detail.startswith(leaf + "["):
        return base + detail[len(leaf) :]
    return _child_path(base, detail)


def _describe_annotation(annotation: object) -> str:
    if isinstance(annotation, type):
        return annotation.__name__
    if annotation is _NONE_TYPE:
        return "null"
    return str(annotation)


def _branch_name(annotation: object) -> str:
    if isinstance(annotation, typing.TypeAliasType):
        return annotation.__name__
    return _describe_annotation(annotation)


def _strict_json_loads(text: str) -> object:
    def reject_constant(value: str) -> object:
        raise ValueError(f"non-finite JSON number {value!r} is not allowed")

    def object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON object key {key!r}")
            result[key] = value
        return result

    return json.loads(text, parse_constant=reject_constant, object_pairs_hook=object_pairs)


class _Decoder:
    def __init__(self, operation: str) -> None:
        self.operation = operation
        self._aliases: dict[str, object] = {}

    def decode(self, annotation: object, value: object, path: str = "") -> object:
        return self._decode(annotation, value, path, sibling=None)

    # ------------------------------------------------------------------
    # Core recursive decoder
    # ------------------------------------------------------------------
    def _decode(
        self,
        annotation: object,
        value: object,
        path: str,
        *,
        sibling: Mapping[str, object] | None,
    ) -> object:
        if annotation is None or annotation is _NONE_TYPE:
            if value is not None:
                self._fail(path, "expected null", kind="wrong_type", specificity=4)
            return None
        if annotation is Any or annotation is object or annotation is typing.Any:
            return value
        if isinstance(annotation, str):
            alias = self._aliases.get(annotation)
            if alias is None:
                self._fail(
                    path,
                    f"unsupported unresolved annotation {annotation!r}",
                    kind="wrong_type",
                    specificity=1,
                )
            return self._decode(alias, value, path, sibling=sibling)
        if isinstance(annotation, typing.TypeAliasType):
            previous = self._aliases.get(annotation.__name__, _MISSING)
            self._aliases[annotation.__name__] = annotation
            try:
                return self._decode(annotation.__value__, value, path, sibling=sibling)
            finally:
                if previous is _MISSING:
                    self._aliases.pop(annotation.__name__, None)
                else:
                    self._aliases[annotation.__name__] = previous

        origin = typing.get_origin(annotation)
        if origin is not None:
            args = typing.get_args(annotation)
            if origin is typing.Union or origin is types.UnionType:
                return self._decode_union(args, value, path, sibling=sibling)
            if origin is typing.Literal:
                for arg in args:
                    if type(value) is type(arg) and value == arg:
                        return value
                self._fail(
                    path,
                    f"expected one of {list(args)!r}",
                    kind="invalid_value",
                    specificity=5,
                )
            if origin is tuple:
                return self._decode_tuple(args, value, path)
            if origin in (list, Sequence):
                return self._decode_sequence(args, value, path, as_list=origin is list)
            if origin in (set, frozenset, AbstractSet):
                return self._decode_set(origin, args, value, path)
            if origin in (dict, Mapping):
                return self._decode_mapping(args, value, path)
            self._fail(
                path,
                f"unsupported generic annotation {annotation!r}",
                kind="wrong_type",
                specificity=1,
            )

        if isinstance(annotation, type):
            return self._decode_class(annotation, value, path, sibling=sibling)
        self._fail(
            path,
            f"unsupported annotation {annotation!r}",
            kind="wrong_type",
            specificity=1,
        )

    def _decode_class(
        self,
        annotation: type[object],
        value: object,
        path: str,
        *,
        sibling: Mapping[str, object] | None,
    ) -> object:
        if annotation in _DOMAIN_ID_TYPES:
            if isinstance(value, annotation):
                return value
            if isinstance(value, uuid.UUID):
                id_type = cast("type[DivisionId] | type[PlayerId] | type[TournamentId]", annotation)
                return id_type(value)
            if not isinstance(value, str):
                self._fail(
                    path,
                    f"expected UUID string for {annotation.__name__}",
                    kind="wrong_type",
                    specificity=5,
                )
            try:
                id_type = cast("type[DivisionId] | type[PlayerId] | type[TournamentId]", annotation)
                return id_type(uuid.UUID(value))
            except (ValueError, AttributeError, TypeError):
                self._fail(
                    path,
                    f"invalid UUID string for {annotation.__name__}: {value!r}",
                    kind="invalid_value",
                    specificity=5,
                )
        if annotation is uuid.UUID:
            if isinstance(value, uuid.UUID):
                return value
            if not isinstance(value, str):
                self._fail(path, "expected UUID string", kind="wrong_type", specificity=5)
            try:
                return uuid.UUID(value)
            except (ValueError, AttributeError, TypeError):
                self._fail(
                    path, f"invalid UUID string: {value!r}", kind="invalid_value", specificity=5
                )
        if annotation is datetime.datetime:
            if isinstance(value, datetime.datetime):
                return value
            if not isinstance(value, str):
                self._fail(path, "expected ISO date-time string", kind="wrong_type", specificity=5)
            try:
                return datetime.datetime.fromisoformat(value)
            except ValueError:
                self._fail(
                    path,
                    f"invalid ISO date-time string: {value!r}",
                    kind="invalid_value",
                    specificity=5,
                )
        if annotation is Decimal:
            if isinstance(value, Decimal):
                return value
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                self._fail(
                    path, "expected decimal string or number", kind="wrong_type", specificity=5
                )
            try:
                return Decimal(str(value))
            except Exception:
                self._fail(
                    path, f"invalid decimal value: {value!r}", kind="invalid_value", specificity=5
                )
        if issubclass(annotation, enum.Enum):
            return self._decode_enum(annotation, value, path)
        if dataclasses.is_dataclass(annotation):
            return self._decode_dataclass(annotation, value, path, sibling=sibling)
        if annotation is bool:
            if not isinstance(value, bool):
                self._fail(path, "expected boolean", kind="wrong_type", specificity=5)
            return value
        if annotation is int:
            if isinstance(value, bool) or not isinstance(value, int):
                self._fail(path, "expected integer", kind="wrong_type", specificity=5)
            return value
        if annotation is float:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                self._fail(path, "expected number", kind="wrong_type", specificity=5)
            return float(value)
        if annotation is str:
            if not isinstance(value, str):
                self._fail(path, "expected string", kind="wrong_type", specificity=5)
            return value
        if annotation is bytes:
            if isinstance(value, bytes):
                return value
            if not isinstance(value, str):
                self._fail(path, "expected base64 string", kind="wrong_type", specificity=5)
            try:
                return base64.b64decode(value, validate=True)
            except Exception:
                self._fail(path, "invalid base64 string", kind="invalid_value", specificity=5)
        self._fail(
            path,
            f"unsupported input type {annotation.__name__}",
            kind="wrong_type",
            specificity=1,
        )

    def _decode_enum(self, annotation: type[enum.Enum], value: object, path: str) -> enum.Enum:
        if isinstance(value, annotation):
            return value
        for member in annotation:
            raw = member.value
            if type(value) is type(raw) and value == raw:
                return member
        allowed = [member.value for member in annotation]
        self._fail(
            path,
            f"expected one of {allowed!r} for {annotation.__name__}",
            kind="invalid_value",
            specificity=5,
        )

    # ------------------------------------------------------------------
    # Dataclasses and discriminators
    # ------------------------------------------------------------------
    def _decode_dataclass(
        self,
        annotation: type[object],
        value: object,
        path: str,
        *,
        sibling: Mapping[str, object] | None,
    ) -> object:
        del sibling
        if not isinstance(value, Mapping):
            self._fail(
                path,
                f"expected object for {annotation.__name__}",
                kind="wrong_type",
                specificity=4,
            )
        raw_any = cast("Mapping[object, object]", value)
        for key in raw_any:
            if not isinstance(key, str):
                self._fail(
                    path,
                    "object keys must be strings",
                    kind="wrong_type",
                    specificity=4,
                )
        raw = cast("dict[str, object]", dict(raw_any))
        hints = _hints(annotation)
        fields = dataclasses.fields(cast(Any, annotation))
        field_names = {field.name for field in fields}
        discriminators = _discriminator_map(annotation)
        allowed = field_names | set(discriminators)
        unknown = sorted(key for key in raw if key not in allowed)
        if unknown:
            key = unknown[0]
            names = ", ".join(repr(item) for item in unknown)
            self._fail(
                _child_path(path, key),
                f"unknown field(s) {names} for {annotation.__name__}",
                kind="unknown_field",
                specificity=2,
            )
        for name, expected in discriminators.items():
            if name in raw:
                actual = raw[name]
                if not isinstance(actual, str) or actual != expected:
                    self._fail(
                        _child_path(path, name),
                        f"expected discriminator {name}={expected!r}, got {actual!r}",
                        kind="invalid_value",
                        specificity=6,
                    )

        kwargs: dict[str, object] = {}
        for field in fields:
            hint = hints.get(field.name)
            if hint is None:
                self._fail(
                    path,
                    f"missing type annotation for {annotation.__name__}.{field.name}",
                    kind="wrong_type",
                    specificity=1,
                )
            child_path = _child_path(path, field.name)
            if field.name in raw:
                kwargs[field.name] = self._decode(
                    hint,
                    raw[field.name],
                    child_path,
                    sibling=raw,
                )
            elif field.default is _MISSING and field.default_factory is _MISSING:
                self._fail(
                    child_path,
                    f"missing required field {field.name!r} for {annotation.__name__}",
                    kind="missing_field",
                    specificity=3,
                )
        try:
            return cast(Any, annotation)(**kwargs)
        except InvalidValueError as error:
            self._raise_constructed_error(
                _join_domain_path(path, error.field),
                str(error),
            )
        except PlanValidationError as error:
            self._raise_constructed_error(
                _join_domain_path(path, error.path),
                error.message,
            )
        except (DomainError, PlanError) as error:
            self._raise_constructed_error(path, str(error))
        except (ValueError, TypeError) as error:
            self._raise_constructed_error(path, str(error))

    def _raise_constructed_error(self, path: str, message: str) -> typing.NoReturn:
        self._fail(path, message, kind="invalid_value", specificity=6)

    # ------------------------------------------------------------------
    # Containers
    # ------------------------------------------------------------------
    def _decode_tuple(
        self, args: tuple[object, ...], value: object, path: str
    ) -> tuple[object, ...]:
        if not isinstance(value, (list, tuple)):
            self._fail(path, "expected array", kind="wrong_type", specificity=4)
        items = list(value)
        if not args:
            return tuple(items)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(
                self._decode(args[0], item, _index_path(path, index), sibling=None)
                for index, item in enumerate(items)
            )
        if len(items) != len(args):
            self._fail(
                path,
                f"expected array of length {len(args)}, got {len(items)}",
                kind="invalid_value",
                specificity=4,
            )
        return tuple(
            self._decode(arg, item, _index_path(path, index), sibling=None)
            for index, (arg, item) in enumerate(zip(args, items, strict=True))
        )

    def _decode_sequence(
        self, args: tuple[object, ...], value: object, path: str, *, as_list: bool
    ) -> list[object] | tuple[object, ...]:
        if not isinstance(value, (list, tuple)):
            self._fail(path, "expected array", kind="wrong_type", specificity=4)
        items = list(value)
        if not args:
            return items if as_list else tuple(items)
        decoded = [
            self._decode(args[0], item, _index_path(path, index), sibling=None)
            for index, item in enumerate(items)
        ]
        return decoded if as_list else tuple(decoded)

    def _decode_set(
        self, origin: object, args: tuple[object, ...], value: object, path: str
    ) -> set[object] | frozenset[object]:
        if not isinstance(value, (list, tuple)):
            self._fail(path, "expected array", kind="wrong_type", specificity=4)
        items = list(value)
        decoded = (
            [
                self._decode(args[0], item, _index_path(path, index), sibling=None)
                for index, item in enumerate(items)
            ]
            if args
            else items
        )
        try:
            if origin is frozenset:
                return frozenset(decoded)
            return set(decoded)
        except TypeError:
            self._fail(
                path,
                "array items must be hashable for set input",
                kind="invalid_value",
                specificity=4,
            )

    def _decode_mapping(
        self, args: tuple[object, ...], value: object, path: str
    ) -> dict[str, object]:
        if not isinstance(value, Mapping):
            self._fail(path, "expected object mapping", kind="wrong_type", specificity=4)
        raw_any = cast("Mapping[object, object]", value)
        for key in raw_any:
            if not isinstance(key, str):
                self._fail(path, "mapping keys must be strings", kind="wrong_type", specificity=4)
        raw = cast("dict[str, object]", dict(raw_any))
        if not args:
            return {key: raw[key] for key in sorted(raw)}
        key_type, value_type = args[0], args[1]
        if key_type is not str:
            self._fail(
                path,
                "only string-keyed mappings are supported",
                kind="wrong_type",
                specificity=4,
            )
        result: dict[str, object] = {}
        for key in sorted(raw):
            result[key] = self._decode(
                value_type,
                raw[key],
                _child_path(path, key),
                sibling=None,
            )
        return result

    # ------------------------------------------------------------------
    # Unions, optionals, and discriminators
    # ------------------------------------------------------------------
    def _decode_union(
        self,
        args: tuple[object, ...],
        value: object,
        path: str,
        *,
        sibling: Mapping[str, object] | None,
    ) -> object:
        if value is None and any(arg is _NONE_TYPE or arg is None for arg in args):
            return None
        branches = [arg for arg in args if arg is not _NONE_TYPE and arg is not None]
        original_kind_tags = {
            tag for branch in branches if (tag := self._kind_tag(branch)) is not None
        }
        explicit_filtered = False
        if isinstance(value, Mapping):
            raw_mapping = cast("Mapping[str, object]", value)
            for discriminator_name in _DISCRIMINATOR_NAMES:
                if discriminator_name not in raw_mapping:
                    continue
                declares = any(
                    isinstance(branch, type)
                    and dataclasses.is_dataclass(branch)
                    and discriminator_name in _discriminator_map(branch)
                    for branch in branches
                )
                if not declares:
                    continue
                actual = raw_mapping[discriminator_name]
                matching: list[object] = [
                    branch
                    for branch in branches
                    if isinstance(branch, type)
                    and dataclasses.is_dataclass(branch)
                    and _discriminator_map(branch).get(discriminator_name) == actual
                ]
                if not matching:
                    allowed_values = sorted(
                        {
                            _discriminator_map(branch)[discriminator_name]
                            for branch in branches
                            if isinstance(branch, type)
                            and dataclasses.is_dataclass(branch)
                            and discriminator_name in _discriminator_map(branch)
                        }
                    )
                    self._fail(
                        _child_path(path, discriminator_name),
                        f"unknown {discriminator_name} discriminator value {actual!r}; "
                        f"expected one of {allowed_values!r}",
                        kind="invalid_value",
                        specificity=6,
                    )
                branches = matching
                explicit_filtered = True

        # Strategy options unions can be disambiguated by the sibling strategy
        # field in PairRoundInput/ScheduleEntry, including unknown/future strategies.
        if (
            isinstance(value, Mapping)
            and sibling is not None
            and isinstance(sibling, Mapping)
            and original_kind_tags
        ):
            context_tag = self._strategy_context_tag(
                sibling.get("strategy"),
                available_tags=original_kind_tags,
            )
            if context_tag is not None:
                matching_strategy = [
                    branch for branch in branches if self._kind_tag(branch) == context_tag
                ]
                if matching_strategy:
                    branches = matching_strategy
                elif explicit_filtered:
                    self._fail(
                        _child_path(path, "kind"),
                        f"strategy context selects {context_tag!r} options, which conflicts "
                        "with the supplied options discriminator",
                        kind="invalid_value",
                        specificity=6,
                    )

        successful: list[tuple[object, int]] = []
        failures: list[_DecodeFailure] = []
        for branch in branches:
            try:
                decoded = self._decode(branch, value, path, sibling=None)
            except _DecodeFailure as failure:
                failures.append(failure)
                continue
            successful.append((decoded, self._branch_priority(branch, value)))
        if successful:
            best_priority = max(priority for _, priority in successful)
            top = [decoded for decoded, priority in successful if priority == best_priority]
            if len(top) == 1:
                return top[0]
            names = ", ".join(_branch_name(branch) for branch in branches)
            self._fail(
                path,
                f"ambiguous union input; multiple branches match ({names}); "
                "provide a discriminator or more specific fields",
                kind="ambiguous",
                specificity=1,
            )
        if not failures:
            self._fail(
                path,
                f"no union branch matches; expected one of "
                f"{', '.join(_branch_name(branch) for branch in branches)}",
                kind="wrong_type",
                specificity=2,
            )
        failures.sort(
            key=lambda failure: (
                failure.specificity,
                failure.path.count("."),
                failure.path.count("["),
                failure.kind,
            ),
            reverse=True,
        )
        best = failures[0]
        raise best

    @staticmethod
    def _kind_tag(branch: object) -> str | None:
        if isinstance(branch, type) and dataclasses.is_dataclass(branch):
            return _discriminator_map(branch).get("kind")
        return None

    @staticmethod
    def _strategy_context_tag(
        strategy: object,
        *,
        available_tags: set[str],
    ) -> str | None:
        identifier: object = None
        if isinstance(strategy, Mapping):
            identifier = cast("Mapping[str, object]", strategy).get("identifier")
        else:
            identifier = getattr(strategy, "identifier", None)
        if not isinstance(identifier, str):
            return None
        if identifier in available_tags:
            return identifier
        if "future" in available_tags:
            return "future"
        return None

    def _branch_priority(self, branch: object, value: object) -> int:
        origin = typing.get_origin(branch)
        if origin is not None:
            if origin is typing.Literal:
                return 6
            if origin is tuple or origin in (list, Sequence):
                return 4 if isinstance(value, (list, tuple)) else 1
            if origin in (dict, Mapping):
                return 3 if isinstance(value, Mapping) else 1
            if origin is typing.Union or origin is types.UnionType:
                return 2
            return 2
        if isinstance(branch, type) and issubclass(branch, enum.Enum):
            if isinstance(value, branch):
                return 6
            return (
                5 if any(type(value) is type(m.value) and value == m.value for m in branch) else 1
            )
        if isinstance(branch, type) and dataclasses.is_dataclass(branch):
            return 3 if isinstance(value, Mapping) else 1
        if branch is bool:
            return 6 if isinstance(value, bool) else 1
        if branch is int:
            return 6 if isinstance(value, int) and not isinstance(value, bool) else 1
        if branch is float:
            return (
                6
                if isinstance(value, float)
                else (2 if isinstance(value, int) and not isinstance(value, bool) else 1)
            )
        if branch is str:
            return 6 if isinstance(value, str) else 1
        if branch is bytes:
            return 4 if isinstance(value, str) else 1
        if branch in (Any, object, typing.Any):
            return 0
        return 2

    def _fail(
        self,
        path: str,
        message: str,
        *,
        kind: str,
        specificity: int,
    ) -> typing.NoReturn:
        raise _DecodeFailure(message, path=path, kind=kind, specificity=specificity)


def _parse_arguments(operation: str, arguments: object) -> dict[str, object]:
    if isinstance(arguments, str):
        try:
            parsed = _strict_json_loads(arguments)
        except (json.JSONDecodeError, ValueError) as error:
            raise InvalidOperationInputError(
                operation,
                f"arguments must be valid JSON: {error}",
                field="arguments",
            ) from None
        if not isinstance(parsed, dict):
            raise InvalidOperationInputError(
                operation,
                "arguments must be a JSON object",
                field="arguments",
            )
        return cast("dict[str, object]", parsed)
    if isinstance(arguments, Mapping):
        raw_any = cast("Mapping[object, object]", arguments)
        if any(not isinstance(key, str) for key in raw_any):
            raise InvalidOperationInputError(
                operation,
                "argument object keys must be strings",
                field="arguments",
            )
        return cast("dict[str, object]", dict(raw_any))
    raise InvalidOperationInputError(
        operation,
        "arguments must be a JSON object mapping or JSON object text",
        field="arguments",
    )


def decode_operation_input(operation: OperationEntry | str, arguments: object) -> object:
    """Decode JSON-compatible arguments into the registry entry's frozen input."""
    entry = operation if isinstance(operation, OperationEntry) else get_operation(operation)
    raw = _parse_arguments(entry.name, arguments)
    decoder = _Decoder(entry.name)
    try:
        return decoder.decode(entry.input_type, raw)
    except _DecodeFailure as failure:
        raise InvalidOperationInputError(
            entry.name,
            failure.message,
            field=failure.path or None,
        ) from None


# Alias for callers naming the provider tool-call boundary explicitly.
decode_tool_call_arguments = decode_operation_input


def parse_json_arguments(operation: str, arguments: object) -> dict[str, object]:
    """Parse provider/tool arguments (mapping or strict JSON object text)."""
    return _parse_arguments(operation, arguments)


def decode_value(
    annotation: object,
    value: object,
    *,
    operation: str = "<value>",
    path: str = "",
) -> object:
    """Decode a raw JSON-compatible value using the same annotation rules."""
    decoder = _Decoder(operation)
    try:
        return decoder.decode(annotation, value, path)
    except _DecodeFailure as failure:
        raise InvalidOperationInputError(
            operation,
            failure.message,
            field=failure.path or None,
        ) from None


__all__ = [
    "decode_operation_input",
    "decode_tool_call_arguments",
    "decode_value",
    "parse_json_arguments",
]
