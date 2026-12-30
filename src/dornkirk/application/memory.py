"""In-memory implementation of the per-tournament repository contract."""

from dornkirk.application.audit import AuditEntry
from dornkirk.application.errors import (
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
)
from dornkirk.application.repository import validate_create, validate_save
from dornkirk.domain import Tournament


class InMemoryTournamentRepository:
    """Repository used by application tests and lightweight in-memory callers."""

    def __init__(self) -> None:
        self._tournament: Tournament | None = None
        self._audit: list[AuditEntry] = []

    def create(self, tournament: Tournament, audit_entry: AuditEntry) -> None:
        if self._tournament is not None:
            raise TournamentAlreadyExistsError
        validate_create(tournament, audit_entry)
        self._tournament = tournament
        self._audit.append(audit_entry)

    def get(self) -> Tournament:
        if self._tournament is None:
            raise TournamentNotFoundError
        return self._tournament

    def save(
        self,
        tournament: Tournament,
        *,
        expected_version: int,
        audit_entry: AuditEntry,
    ) -> None:
        current = self.get()
        validate_save(
            current,
            tournament,
            expected_version=expected_version,
            audit_entry=audit_entry,
        )
        self._tournament = tournament
        self._audit.append(audit_entry)

    def audit_history(self) -> tuple[AuditEntry, ...]:
        if self._tournament is None:
            raise TournamentNotFoundError
        return tuple(self._audit)
