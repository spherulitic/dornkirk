"""Runtime services supplied to the application layer."""

from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from dornkirk.domain import DivisionId, PlayerId, TournamentId


class Clock(Protocol):
    """Source of timezone-aware timestamps."""

    def now(self) -> datetime: ...


class SystemClock:
    """Production clock using the current UTC time."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class IdGenerator(Protocol):
    """Source of stable identifiers for new domain objects."""

    def new_tournament_id(self) -> TournamentId: ...

    def new_division_id(self) -> DivisionId: ...

    def new_player_id(self) -> PlayerId: ...


class Uuid4IdGenerator:
    """Production identifier generator backed by random UUID4 values."""

    def new_tournament_id(self) -> TournamentId:
        return TournamentId(uuid4())

    def new_division_id(self) -> DivisionId:
        return DivisionId(uuid4())

    def new_player_id(self) -> PlayerId:
        return PlayerId(uuid4())
