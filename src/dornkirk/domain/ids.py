"""Typed identifiers used by the domain model."""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class TournamentId:
    """Stable identity for a tournament."""

    value: UUID

    def __str__(self) -> str:
        return str(self.value)


@dataclass(frozen=True, slots=True)
class DivisionId:
    """Stable identity for a division within a tournament."""

    value: UUID

    def __str__(self) -> str:
        return str(self.value)


@dataclass(frozen=True, slots=True)
class PlayerId:
    """Stable identity for a player within a tournament."""

    value: UUID

    def __str__(self) -> str:
        return str(self.value)
