"""Deterministic bounded JSON conversion with explicit truncation metadata.

Limits cover serialized characters, collection items, nesting depth, and string
length. Truncation is always reported through :class:`TruncationEvent` records
(including original/returned/omitted counts and a summary) rather than silently
dropping values. Runtime tool results retain a full-result handle alongside the
bounded model payload.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from dornkirk.application.schemas import JsonObject, JsonValue
from dornkirk.assistant.serialization import to_json_value

_DEPTH_MARKER = "__dornkirk_truncated__"
_STRING_SUFFIX = "…[truncated]"


@dataclass(frozen=True, slots=True)
class BoundsConfig:
    """Configurable limits applied to model-facing tool result payloads."""

    max_chars: int = 12000
    max_items: int = 100
    max_depth: int = 8
    max_string_length: int = 2000

    def __post_init__(self) -> None:
        for label, value, minimum in (
            ("max_chars", self.max_chars, 2),
            ("max_items", self.max_items, 0),
            ("max_depth", self.max_depth, 0),
            ("max_string_length", self.max_string_length, 0),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise ValueError(f"{label} must be an integer >= {minimum}")


@dataclass(frozen=True, slots=True)
class TruncationEvent:
    """One explicit structural or character-budget truncation record."""

    path: str
    kind: str
    original: int
    returned: int
    omitted: int
    message: str

    def to_json(self) -> JsonObject:
        return {
            "path": self.path,
            "kind": self.kind,
            "original": self.original,
            "returned": self.returned,
            "omitted": self.omitted,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class BoundedJson:
    """A bounded JSON value plus explicit truncation and full-result metadata."""

    value: JsonValue
    truncated: bool
    original_chars: int
    returned_chars: int
    original_items: int
    returned_items: int
    events: tuple[TruncationEvent, ...]
    omitted_summary: str
    full_result_handle: str | None = None

    def metadata(self) -> JsonObject:
        """Return the explicit truncation/retrieval metadata object."""
        return {
            "truncated": self.truncated,
            "original_chars": self.original_chars,
            "returned_chars": self.returned_chars,
            "original_items": self.original_items,
            "returned_items": self.returned_items,
            "omitted": [event.to_json() for event in self.events],
            "omitted_summary": self.omitted_summary,
            "full_result_handle": self.full_result_handle,
        }


def _serialized_chars(value: JsonValue) -> int:
    return len(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    )


def _count_items(value: JsonValue) -> int:
    if isinstance(value, list):
        return len(value) + sum(_count_items(item) for item in value)
    if isinstance(value, dict):
        return len(value) + sum(_count_items(item) for item in value.values())
    return 0


def _child_path(path: str, key: str) -> str:
    return f"{path}.{key}"


def _index_path(path: str, index: int) -> str:
    return f"{path}[{index}]"


def _truncate_string(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= len(_STRING_SUFFIX):
        if limit == 1:
            return "…"
        return _STRING_SUFFIX[:limit]
    return text[: limit - len(_STRING_SUFFIX)] + _STRING_SUFFIX


def _record_event(
    events: list[TruncationEvent],
    *,
    path: str,
    kind: str,
    original: int,
    returned: int,
    message: str,
) -> None:
    omitted = max(0, original - returned)
    for index, existing in enumerate(events):
        if existing.path == path and existing.kind == kind:
            events[index] = TruncationEvent(
                path=path,
                kind=kind,
                original=existing.original,
                returned=returned,
                omitted=max(0, existing.original - returned),
                message=message,
            )
            return
    events.append(
        TruncationEvent(
            path=path,
            kind=kind,
            original=original,
            returned=returned,
            omitted=omitted,
            message=message,
        )
    )


def _structural_bound(
    value: JsonValue,
    config: BoundsConfig,
    *,
    path: str,
    depth: int,
    events: list[TruncationEvent],
) -> JsonValue:
    if isinstance(value, str):
        if len(value) > config.max_string_length:
            truncated = _truncate_string(value, config.max_string_length)
            _record_event(
                events,
                path=path,
                kind="string",
                original=len(value),
                returned=len(truncated),
                message=(
                    f"string length {len(value)} exceeded max_string_length "
                    f"{config.max_string_length}; kept {len(truncated)} characters"
                ),
            )
            return truncated
        return value
    if isinstance(value, list):
        if depth >= config.max_depth:
            original_items = len(value)
            _record_event(
                events,
                path=path,
                kind="depth",
                original=original_items,
                returned=0,
                message=(
                    f"array at nesting depth {depth} exceeded max_depth {config.max_depth}; "
                    f"omitted {original_items} item(s)"
                ),
            )
            return {
                _DEPTH_MARKER: "max_depth",
                "original_type": "array",
                "original_items": original_items,
            }
        kept = value[: config.max_items]
        if len(value) > config.max_items:
            _record_event(
                events,
                path=path,
                kind="items",
                original=len(value),
                returned=len(kept),
                message=(
                    f"array length {len(value)} exceeded max_items {config.max_items}; "
                    f"omitted {len(value) - len(kept)} item(s)"
                ),
            )
        return [
            _structural_bound(
                item,
                config,
                path=_index_path(path, index),
                depth=depth + 1,
                events=events,
            )
            for index, item in enumerate(kept)
        ]
    if isinstance(value, dict):
        if depth >= config.max_depth:
            original_items = len(value)
            _record_event(
                events,
                path=path,
                kind="depth",
                original=original_items,
                returned=0,
                message=(
                    f"object at nesting depth {depth} exceeded max_depth {config.max_depth}; "
                    f"omitted {original_items} key(s)"
                ),
            )
            return {
                _DEPTH_MARKER: "max_depth",
                "original_type": "object",
                "original_items": original_items,
            }
        keys = sorted(value)
        kept_keys = keys[: config.max_items]
        if len(keys) > config.max_items:
            _record_event(
                events,
                path=path,
                kind="items",
                original=len(keys),
                returned=len(kept_keys),
                message=(
                    f"object size {len(keys)} exceeded max_items {config.max_items}; "
                    f"omitted {len(keys) - len(kept_keys)} key(s)"
                ),
            )
        return {
            key: _structural_bound(
                value[key],
                config,
                path=_child_path(path, key),
                depth=depth + 1,
                events=events,
            )
            for key in kept_keys
        }
    return value


type _PathPart = str | int


def _replace_at(root: JsonValue, path: tuple[_PathPart, ...], new_value: JsonValue) -> JsonValue:
    if not path:
        return new_value
    head = path[0]
    if isinstance(root, list) and isinstance(head, int):
        items = list(root)
        items[head] = _replace_at(items[head], path[1:], new_value)
        return items
    if isinstance(root, dict) and isinstance(head, str):
        updated = dict(root)
        updated[head] = _replace_at(updated[head], path[1:], new_value)
        return updated
    return new_value


def _find_shrink_target(
    value: JsonValue, path: tuple[_PathPart, ...]
) -> tuple[JsonValue, tuple[_PathPart, ...]] | None:
    """Return the largest shrinkable node (by serialized size) and its path."""
    candidates: list[tuple[int, str, tuple[_PathPart, ...], JsonValue]] = []

    def visit(node: JsonValue, node_path: tuple[_PathPart, ...]) -> None:
        shrinkable = (
            (isinstance(node, str) and len(node) > 1)
            or (isinstance(node, list) and len(node) > 0)
            or (isinstance(node, dict) and len(node) > 0)
        )
        if shrinkable:
            candidates.append(
                (
                    _serialized_chars(node),
                    _format_path(node_path),
                    node_path,
                    node,
                )
            )
        if isinstance(node, list):
            for index, item in enumerate(node):
                visit(item, (*node_path, index))
        elif isinstance(node, dict):
            for key in sorted(node):
                visit(node[key], (*node_path, key))

    visit(value, path)
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, _, best_path, best_value = candidates[0]
    return best_value, best_path


def _format_path(parts: tuple[_PathPart, ...]) -> str:
    result = "$"
    for part in parts:
        result = f"{result}[{part}]" if isinstance(part, int) else f"{result}.{part}"
    return result


def _shrink_node(
    root: JsonValue,
    node: JsonValue,
    path: tuple[_PathPart, ...],
    events: list[TruncationEvent],
) -> JsonValue:
    event_path = _format_path(path)
    replacement: JsonValue
    if isinstance(node, str):
        new_length = max(1, len(node) // 2)
        if new_length >= len(node):
            new_length = len(node) - 1
        replacement = _truncate_string(node, new_length)
        _record_event(
            events,
            path=event_path,
            kind="string",
            original=len(node),
            returned=len(replacement),
            message=(
                f"string shortened to fit max_chars; kept {len(replacement)} of "
                f"{len(node)} characters"
            ),
        )
    elif isinstance(node, list):
        new_length = len(node) // 2
        replacement = node[:new_length]
        _record_event(
            events,
            path=event_path,
            kind="items",
            original=len(node),
            returned=len(replacement),
            message=(
                f"array shortened to fit max_chars; kept {len(replacement)} of {len(node)} item(s)"
            ),
        )
    else:
        assert isinstance(node, dict)
        keys = sorted(node)
        new_length = len(keys) // 2
        replacement = {key: node[key] for key in keys[:new_length]}
        _record_event(
            events,
            path=event_path,
            kind="items",
            original=len(keys),
            returned=len(replacement),
            message=(
                f"object shortened to fit max_chars; kept {len(replacement)} of {len(keys)} key(s)"
            ),
        )
    return _replace_at(root, path, replacement)


def _omitted_summary(events: tuple[TruncationEvent, ...]) -> str:
    if not events:
        return "No data omitted."
    by_kind: dict[str, int] = {}
    for event in events:
        by_kind[event.kind] = by_kind.get(event.kind, 0) + event.omitted
    parts = ", ".join(f"{kind} omitted {count}" for kind, count in sorted(by_kind.items()))
    return f"Truncated {len(events)} region(s): {parts}; see omitted[] for paths."


def bound_json(
    value: object,
    *,
    config: BoundsConfig | None = None,
    full_result_handle: str | None = None,
) -> BoundedJson:
    """Convert and bound a value deterministically with explicit metadata."""
    bounds = BoundsConfig() if config is None else config
    full_value = to_json_value(value)
    original_chars = _serialized_chars(full_value)
    original_items = _count_items(full_value)
    events: list[TruncationEvent] = []

    bounded = _structural_bound(
        full_value,
        bounds,
        path="$",
        depth=0,
        events=events,
    )
    char_reduced = False
    while _serialized_chars(bounded) > bounds.max_chars:
        char_reduced = True
        target = _find_shrink_target(bounded, ())
        if target is None:
            break
        node, path = target
        bounded = _shrink_node(bounded, node, path, events)
    returned_chars = _serialized_chars(bounded)
    if char_reduced or returned_chars > bounds.max_chars:
        _record_event(
            events,
            path="$",
            kind="characters",
            original=original_chars,
            returned=returned_chars,
            message=(
                f"serialized result reduced to fit max_chars {bounds.max_chars}; "
                f"kept {returned_chars} of {original_chars} characters"
            ),
        )
    # If even the minimal structure cannot fit under a tiny max_chars, replace
    # the value with an explicit compact truncation marker.
    if returned_chars > bounds.max_chars:
        marker: JsonObject = {
            _DEPTH_MARKER: "max_chars",
            "original_chars": original_chars,
        }
        bounded = marker
        returned_chars = _serialized_chars(bounded)

    events_sorted = tuple(sorted(events, key=lambda item: (item.path, item.kind, item.message)))
    return BoundedJson(
        value=bounded,
        truncated=bool(events_sorted),
        original_chars=original_chars,
        returned_chars=returned_chars,
        original_items=original_items,
        returned_items=_count_items(bounded),
        events=events_sorted,
        omitted_summary=_omitted_summary(events_sorted),
        full_result_handle=full_result_handle,
    )


__all__ = [
    "BoundedJson",
    "BoundsConfig",
    "TruncationEvent",
    "bound_json",
]
