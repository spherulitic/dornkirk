"""Deterministic JSON-compatible schemas for registry contracts.

The representation is a conservative JSON-Schema-like subset built using only the
standard library and the registry's existing typed contracts. It is intentionally
stable: repeated calls and JSON round trips preserve the same structures, and object
properties follow dataclass declaration order. Recursive type aliases and dataclasses
are emitted safely with deterministic ``$defs``/``$ref`` entries.
"""

import dataclasses
import datetime
import enum
import importlib
import sys
import types
import typing
import uuid
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
from typing import Any, ClassVar, cast

from dornkirk.application.registry import OPERATION_REGISTRY, OperationEntry
from dornkirk.domain.ids import DivisionId, PlayerId, TournamentId

type JsonValue = str | int | float | bool | list["JsonValue"] | dict[str, "JsonValue"] | None
type JsonObject = dict[str, JsonValue]

_DOMAIN_ID_TYPES: tuple[type[object], ...] = (TournamentId, DivisionId, PlayerId)
_MISSING = dataclasses.MISSING


def _json_literal(value: object) -> JsonValue:
    if isinstance(value, enum.Enum):
        return _json_literal(value.value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (tuple, list)):
        return [_json_literal(item) for item in value]
    raise TypeError(f"Value {value!r} is not JSON-serializable.")


_FALLBACK_MODULES = (
    "dornkirk.domain",
    "dornkirk.pairing",
    "dornkirk.rules",
    "dornkirk.tournament_plan",
    "dornkirk.application",
)


def _module_namespace(module_name: str) -> dict[str, object]:
    try:
        module = importlib.import_module(module_name)
    except ImportError:
        return {}
    return dict(vars(module))


def _fallback_namespace(cls: type[object]) -> dict[str, object]:
    """Prefer names visible from the dataclass's own package before other packages."""
    module_name = cls.__module__
    package_name = module_name.rsplit(".", 1)[0] if "." in module_name else None
    candidate_modules: list[str] = []
    if package_name is not None:
        candidate_modules.append(package_name)
    for fallback in _FALLBACK_MODULES:
        if fallback not in candidate_modules:
            candidate_modules.append(fallback)

    namespace: dict[str, object] = {}
    for candidate in candidate_modules:
        for name, value in _module_namespace(candidate).items():
            namespace.setdefault(name, value)
    return namespace


def _resolved_hints(cls: type[object]) -> dict[str, object]:
    module = sys.modules.get(cls.__module__)
    globalns: dict[str, object] = dict(vars(module)) if module is not None else {}
    try:
        hints = typing.get_type_hints(cls, globalns=globalns)
    except NameError:
        hints = typing.get_type_hints(
            cls,
            globalns=globalns,
            localns=_fallback_namespace(cls),
        )
    return {name: hint for name, hint in hints.items()}


class _SchemaBuilder:
    def __init__(self) -> None:
        self._active: dict[object, str] = {}
        self._definition_names: dict[str, object] = {}
        self._needed_defs: dict[str, JsonObject] = {}
        self._referenced: set[object] = set()
        self._alias_stack: dict[str, object] = {}

    def build(self, annotation: object) -> JsonObject:
        schema = self._schema(annotation)
        if self._needed_defs:
            result = dict(schema)
            result["$defs"] = {name: self._needed_defs[name] for name in sorted(self._needed_defs)}
            return result
        return schema

    def _definition_name(self, annotation: object) -> str:
        base = getattr(annotation, "__name__", None)
        if not isinstance(base, str):
            base = type(annotation).__name__
        owner = self._definition_names.get(base)
        if owner is annotation:
            return base
        if owner is None:
            self._definition_names[base] = annotation
            return base
        suffix = 2
        while True:
            candidate = f"{base}_{suffix}"
            existing = self._definition_names.get(candidate)
            if existing is annotation:
                return candidate
            if existing is None:
                self._definition_names[candidate] = annotation
                return candidate
            suffix += 1

    def _named_schema(
        self, annotation: object, expand: typing.Callable[[], JsonObject]
    ) -> JsonObject:
        active_name = self._active.get(annotation)
        if active_name is not None:
            self._referenced.add(annotation)
            return {"$ref": f"#/$defs/{active_name}"}
        name = self._definition_name(annotation)
        self._active[annotation] = name
        try:
            schema = expand()
        finally:
            del self._active[annotation]
        if annotation in self._referenced:
            self._needed_defs[name] = schema
            return {"$ref": f"#/$defs/{name}"}
        return schema

    def _union_schema(self, args: tuple[object, ...]) -> JsonObject:
        branches: list[JsonValue] = []
        for arg in args:
            branch = self._schema(arg)
            nested = branch.get("anyOf")
            if len(branch) == 1 and isinstance(nested, list):
                branches.extend(nested)
            else:
                branches.append(branch)
        return {"anyOf": branches}

    @staticmethod
    def _array_schema(item_schema: JsonObject, *, unique: bool = False) -> JsonObject:
        schema: JsonObject = {"type": "array", "items": item_schema}
        if unique:
            schema["uniqueItems"] = True
        return schema

    def _tuple_schema(self, args: tuple[object, ...]) -> JsonObject:
        if not args:
            return {"type": "array"}
        if len(args) == 2 and args[1] is Ellipsis:
            return self._array_schema(self._schema(args[0]))
        schemas: list[JsonValue] = [self._schema(arg) for arg in args]
        return {
            "type": "array",
            "prefixItems": schemas,
            "minItems": len(schemas),
            "maxItems": len(schemas),
        }

    def _mapping_schema(self, args: tuple[object, ...]) -> JsonObject:
        if not args:
            return {"type": "object"}
        key_type, value_type = args[0], args[1]
        if key_type is not str:
            raise TypeError(
                f"Only string-keyed mappings are supported in schemas, got {key_type!r}."
            )
        return {"type": "object", "additionalProperties": self._schema(value_type)}

    @staticmethod
    def _enum_schema(annotation: type[enum.Enum]) -> JsonObject:
        members = list(annotation)
        values = [_json_literal(member.value) for member in members]
        raw_values = [member.value for member in members]
        if all(isinstance(value, str) for value in raw_values):
            value_type = "string"
        elif all(isinstance(value, bool) for value in raw_values):
            value_type = "boolean"
        elif all(isinstance(value, int) and not isinstance(value, bool) for value in raw_values):
            value_type = "integer"
        elif all(
            isinstance(value, (int, float)) and not isinstance(value, bool) for value in raw_values
        ):
            value_type = "number"
        else:
            raise TypeError(f"Unsupported enum value types for {annotation.__name__}.")
        return {
            "type": value_type,
            "title": annotation.__name__,
            "enum": values,
        }

    def _dataclass_schema(self, annotation: type[object]) -> JsonObject:
        hints = _resolved_hints(annotation)
        properties: JsonObject = {}
        required: list[JsonValue] = []
        for field in dataclasses.fields(cast(Any, annotation)):
            hint = hints.get(field.name)
            if hint is None:
                raise TypeError(f"Missing type annotation for {annotation.__name__}.{field.name}.")
            properties[field.name] = self._schema(hint)
            if field.default is _MISSING and field.default_factory is _MISSING:
                required.append(field.name)
        # ClassVar string discriminators (mode/kind) are not dataclass fields, but
        # exposing them as const properties lets schema consumers disambiguate
        # otherwise structurally overlapping union branches. They are optional in
        # the schema because decoder context can also resolve some unions.
        for discriminator_name in ("kind", "mode"):
            hint = hints.get(discriminator_name)
            if typing.get_origin(hint) is ClassVar:
                value = getattr(annotation, discriminator_name, None)
                if isinstance(value, str):
                    properties[discriminator_name] = {
                        "type": "string",
                        "const": value,
                    }
        return {
            "type": "object",
            "title": annotation.__name__,
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }

    def _class_schema(self, annotation: type[object]) -> JsonObject:
        if annotation in _DOMAIN_ID_TYPES:
            return {
                "type": "string",
                "format": "uuid",
                "title": annotation.__name__,
            }
        if annotation is uuid.UUID:
            return {"type": "string", "format": "uuid"}
        if annotation is datetime.datetime:
            return {"type": "string", "format": "date-time"}
        if annotation is Decimal:
            return {"type": "string", "format": "decimal"}
        if issubclass(annotation, enum.Enum):
            return self._enum_schema(annotation)
        if dataclasses.is_dataclass(annotation):
            return self._named_schema(annotation, lambda: self._dataclass_schema(annotation))
        if annotation is bool:
            return {"type": "boolean"}
        if annotation is int:
            return {"type": "integer"}
        if annotation is float:
            return {"type": "number"}
        if annotation is str:
            return {"type": "string"}
        if annotation is list:
            return {"type": "array"}
        if annotation is tuple:
            return {"type": "array"}
        if annotation is dict:
            return {"type": "object"}
        if annotation is bytes:
            return {"type": "string", "contentEncoding": "base64"}
        raise TypeError(f"Unsupported schema annotation: {annotation!r}.")

    def _schema(self, annotation: object) -> JsonObject:
        if annotation is None or annotation is type(None):
            return {"type": "null"}
        if annotation is Any or annotation is object or annotation is typing.Any:
            return {}
        if isinstance(annotation, str):
            alias = self._alias_stack.get(annotation)
            if alias is None:
                raise TypeError(f"Unsupported schema annotation: {annotation!r}.")
            return self._schema(alias)
        if isinstance(annotation, typing.TypeAliasType):
            alias = annotation

            def expand_alias() -> JsonObject:
                self._alias_stack[alias.__name__] = alias
                try:
                    return self._schema(alias.__value__)
                finally:
                    self._alias_stack.pop(alias.__name__, None)

            return self._named_schema(annotation, expand_alias)

        origin = typing.get_origin(annotation)
        if origin is not None:
            args = typing.get_args(annotation)
            if origin is types.UnionType or origin is typing.Union:
                return self._union_schema(cast(tuple[object, ...], args))
            if origin is typing.Literal:
                values = sorted(
                    (_json_literal(arg) for arg in args),
                    key=lambda value: (type(value).__name__, str(value)),
                )
                return {"enum": values}
            if origin is tuple:
                return self._tuple_schema(cast(tuple[object, ...], args))
            if origin in (list, Sequence):
                if not args:
                    return {"type": "array"}
                return self._array_schema(self._schema(args[0]))
            if origin in (set, frozenset, AbstractSet):
                if not args:
                    return {"type": "array", "uniqueItems": True}
                return self._array_schema(self._schema(args[0]), unique=True)
            if origin in (dict, Mapping):
                return self._mapping_schema(cast(tuple[object, ...], args))
            raise TypeError(f"Unsupported generic schema annotation: {annotation!r}.")

        if isinstance(annotation, type):
            return self._class_schema(annotation)
        raise TypeError(f"Unsupported schema annotation: {annotation!r}.")


def schema_for_type(annotation: object) -> JsonObject:
    """Return a deterministic JSON-compatible schema for a Python type annotation."""
    return _SchemaBuilder().build(annotation)


def _resolve_entry(operation: OperationEntry | str) -> OperationEntry:
    if isinstance(operation, OperationEntry):
        return operation
    return OPERATION_REGISTRY.get(operation)


def input_schema(operation: OperationEntry | str) -> JsonObject:
    """Return the input schema for a registry entry or stable operation name."""
    entry = _resolve_entry(operation)
    return schema_for_type(entry.input_type)


def result_schema(operation: OperationEntry | str) -> JsonObject:
    """Return the result schema for a registry entry or stable operation name."""
    entry = _resolve_entry(operation)
    return schema_for_type(entry.result_type)


def operation_schema(operation: OperationEntry | str) -> JsonObject:
    """Return a complete JSON-compatible schema/manifest view of one entry."""
    entry = _resolve_entry(operation)
    return {
        "name": entry.name,
        "description": entry.description,
        "kind": entry.kind.value,
        "service_method": entry.service_method,
        "audit_operation": entry.audit_operation,
        "confirmation_policy": entry.confirmation_policy.value,
        "preconditions": [
            {"name": precondition.name, "description": precondition.description}
            for precondition in entry.preconditions
        ],
        "errors": [
            {
                "type": shape.error_type.__name__,
                "category": shape.category.value,
                "description": shape.description,
            }
            for shape in entry.error_shapes
        ],
        "input_schema": input_schema(entry),
        "result_schema": result_schema(entry),
    }


__all__ = [
    "JsonObject",
    "JsonValue",
    "input_schema",
    "operation_schema",
    "result_schema",
    "schema_for_type",
]
