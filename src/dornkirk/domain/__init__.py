"""Pure tournament domain model."""

from dornkirk.domain.errors import (
    DivisionNotEmptyError,
    DivisionNotFoundError,
    DomainError,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    NotFoundError,
    PlayerNotFoundError,
    TournamentNotInSetupError,
    TournamentNotReadyError,
)
from dornkirk.domain.ids import DivisionId, PlayerId, TournamentId
from dornkirk.domain.tournament import (
    Division,
    Player,
    PlayerDetails,
    RulesetRef,
    Tournament,
    TournamentStatus,
)

__all__ = [
    "Division",
    "DivisionId",
    "DivisionNotEmptyError",
    "DivisionNotFoundError",
    "DomainError",
    "DuplicateError",
    "InvalidTransitionError",
    "InvalidValueError",
    "NotFoundError",
    "Player",
    "PlayerDetails",
    "PlayerId",
    "PlayerNotFoundError",
    "RulesetRef",
    "Tournament",
    "TournamentId",
    "TournamentNotInSetupError",
    "TournamentNotReadyError",
    "TournamentStatus",
]
