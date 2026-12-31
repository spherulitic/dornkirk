"""Errors raised by application and repository operations."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from dornkirk.domain.ids import DivisionId, PlayerId
from dornkirk.pairing import Diagnostic


class ApplicationError(Exception):
    """Base class for errors outside domain validation."""


class TournamentNotFoundError(ApplicationError):
    """No tournament exists in the repository yet."""

    def __init__(self) -> None:
        super().__init__("No tournament exists in this repository.")


class TournamentAlreadyExistsError(ApplicationError):
    """A repository that already holds a tournament was asked to create another."""

    def __init__(self) -> None:
        super().__init__("This repository already contains a tournament.")


class StaleStateError(ApplicationError):
    """A write was prepared against a state version that is no longer current."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Cannot save state prepared for version {expected_version}; "
            f"the current version is {actual_version}."
        )


class RepositoryInvariantError(ApplicationError):
    """A repository client attempted an internally inconsistent write."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class PairingError(ApplicationError):
    """A pairing request or strategy result was rejected with structured diagnostics."""

    def __init__(self, diagnostics: Sequence[Diagnostic]) -> None:
        items = tuple(diagnostics)
        if not items:
            raise ValueError("PairingError requires at least one diagnostic.")
        self.diagnostics = items
        summary = "; ".join(f"{item.code.value}: {item.message}" for item in items)
        super().__init__(f"Pairing failed: {summary}")


class UnknownOperationError(ApplicationError):
    """No registry entry exists for the requested operation name."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.operation = name
        super().__init__(f"Unknown operation {name!r}.")


class InvalidOperationInputError(ApplicationError):
    """Typed operation arguments failed validation before any change was attempted."""

    def __init__(self, operation: str, message: str, *, field: str | None = None) -> None:
        self.operation = operation
        self.field = field
        self.message = message
        location = operation if field is None else f"{operation}.{field}"
        super().__init__(f"Invalid input for {location}: {message}")


class ReferenceKind(StrEnum):
    """Kind of human-facing tournament reference being resolved."""

    DIVISION = "division"
    PLAYER = "player"


@dataclass(frozen=True, slots=True)
class DivisionCandidate:
    """Structured context for one division matching a human reference."""

    division_id: DivisionId
    name: str


@dataclass(frozen=True, slots=True)
class PlayerCandidate:
    """Structured context for one player matching a human reference."""

    player_id: PlayerId
    name: str
    display_number: int
    division_id: DivisionId
    division_name: str


type ReferenceCandidate = DivisionCandidate | PlayerCandidate


def _candidate_label(candidate: ReferenceCandidate) -> str:
    if isinstance(candidate, DivisionCandidate):
        return f"{candidate.name} ({candidate.division_id})"
    return (
        f"#{candidate.display_number} {candidate.name} "
        f"({candidate.player_id}, division {candidate.division_name} {candidate.division_id})"
    )


class ReferenceResolutionError(ApplicationError):
    """Base class for failures resolving a human-facing reference."""

    def __init__(self, message: str, *, kind: ReferenceKind, query: str) -> None:
        self.kind = kind
        self.query = query
        super().__init__(message)


class AmbiguousReferenceError(ReferenceResolutionError):
    """A human reference matched more than one tournament object."""

    def __init__(
        self,
        kind: ReferenceKind,
        query: str,
        candidates: Sequence[ReferenceCandidate],
    ) -> None:
        items = tuple(candidates)
        if not items:
            raise ValueError("AmbiguousReferenceError requires at least one candidate.")
        self.candidates = items
        labels = "; ".join(_candidate_label(candidate) for candidate in items)
        super().__init__(
            f"Ambiguous {kind.value} reference {query!r}: {labels}.",
            kind=kind,
            query=query,
        )


class ReferenceNotFoundError(ReferenceResolutionError):
    """A human reference matched no tournament object."""

    def __init__(self, kind: ReferenceKind, query: str) -> None:
        super().__init__(
            f"No {kind.value} matches reference {query!r}.",
            kind=kind,
            query=query,
        )
