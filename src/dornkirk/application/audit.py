"""Attribution and audit records for tournament changes."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

type AuditValue = str | int | float | bool | tuple[str, ...] | None
type AuditDetails = tuple[tuple[str, AuditValue], ...]


class ChangeSource(StrEnum):
    """The kind of caller that requested a change."""

    HUMAN = "human"
    AUTOMATED = "automated"
    ASSISTANT = "assistant"


def _clean_label(value: str, field: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field} must not be empty")
    return cleaned


@dataclass(frozen=True, slots=True)
class Actor:
    """An identifiable caller responsible for a change."""

    identifier: str
    display_name: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "identifier", _clean_label(self.identifier, "actor identifier"))
        object.__setattr__(
            self, "display_name", _clean_label(self.display_name, "actor display name")
        )


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Attribution supplied by the caller of a mutation."""

    actor: Actor
    source: ChangeSource


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Immutable record of one successful tournament change."""

    version: int
    timestamp: datetime
    operation: str
    actor: Actor
    source: ChangeSource
    details: AuditDetails = ()

    def __post_init__(self) -> None:
        if isinstance(self.version, bool) or self.version < 1:
            raise ValueError("audit version must be a positive integer")
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("audit timestamp must be timezone-aware")
        operation = _clean_label(self.operation, "audit operation")
        object.__setattr__(self, "operation", operation)

        keys: set[str] = set()
        for key, _ in self.details:
            if not key:
                raise ValueError("audit detail keys must not be empty")
            if key in keys:
                raise ValueError(f"duplicate audit detail key: {key}")
            keys.add(key)

    def details_dict(self) -> dict[str, AuditValue]:
        """Return the structured details as a plain mapping."""
        return dict(self.details)
