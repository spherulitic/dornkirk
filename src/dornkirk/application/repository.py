"""Persistence contract for a single opened tournament."""

from typing import Protocol

from dornkirk.application.audit import AuditEntry
from dornkirk.application.errors import RepositoryInvariantError, StaleStateError
from dornkirk.domain import Tournament


class TournamentRepository(Protocol):
    """Atomic storage and audit boundary for one tournament.

    Implementations must commit the tournament and its matching audit entry
    together, or commit neither.
    """

    def create(self, tournament: Tournament, audit_entry: AuditEntry) -> None: ...

    def get(self) -> Tournament: ...

    def save(
        self,
        tournament: Tournament,
        *,
        expected_version: int,
        audit_entry: AuditEntry,
    ) -> None: ...

    def audit_history(self) -> tuple[AuditEntry, ...]: ...


def validate_create(tournament: Tournament, audit_entry: AuditEntry) -> None:
    """Check the repository contract for an initial write."""
    if tournament.state_version != 1:
        raise RepositoryInvariantError("A new tournament must start at state version 1.")
    if audit_entry.version != tournament.state_version:
        raise RepositoryInvariantError(
            "The creation audit entry must match the tournament state version."
        )


def validate_save(
    current: Tournament,
    tournament: Tournament,
    *,
    expected_version: int,
    audit_entry: AuditEntry,
) -> None:
    """Check concurrency and version consistency for an update."""
    if current.state_version != expected_version:
        raise StaleStateError(expected_version, current.state_version)
    if tournament.id != current.id:
        raise RepositoryInvariantError("A repository cannot replace the tournament identity.")
    expected_next_version = expected_version + 1
    if tournament.state_version != expected_next_version:
        raise RepositoryInvariantError(
            f"Expected new state version {expected_next_version}, got {tournament.state_version}."
        )
    if audit_entry.version != tournament.state_version:
        raise RepositoryInvariantError(
            "The audit entry version must match the saved tournament state version."
        )
