"""Errors raised when a domain operation cannot be applied."""

from dornkirk.domain.ids import DivisionId, PlayerId


class DomainError(Exception):
    """Base class for errors caused by invalid tournament data or changes."""


class InvalidValueError(DomainError):
    """A supplied value does not satisfy a domain rule."""

    def __init__(self, field: str, message: str) -> None:
        self.field = field
        self.message = message
        super().__init__(f"{field}: {message}")


class NotFoundError(DomainError):
    """A requested object does not exist in the tournament."""


class DivisionNotFoundError(NotFoundError):
    """The requested division does not exist."""

    def __init__(self, division_id: DivisionId) -> None:
        self.division_id = division_id
        super().__init__(f"Division {division_id} was not found.")


class PlayerNotFoundError(NotFoundError):
    """The requested player does not exist."""

    def __init__(self, player_id: PlayerId) -> None:
        self.player_id = player_id
        super().__init__(f"Player {player_id} was not found.")


class DuplicateError(DomainError):
    """A change would violate a uniqueness rule."""


class DivisionNotEmptyError(DomainError):
    """A non-empty division was about to be removed."""

    def __init__(self, division_id: DivisionId) -> None:
        self.division_id = division_id
        super().__init__(f"Division {division_id} still contains players.")


class InvalidTransitionError(DomainError):
    """A lifecycle transition is not allowed from the current status."""

    def __init__(self, action: str, current_status: str) -> None:
        self.action = action
        self.current_status = current_status
        super().__init__(f"Cannot {action} when the tournament is {current_status}.")


class TournamentNotInSetupError(DomainError):
    """A setup-only change was attempted after the tournament started."""

    def __init__(self, operation: str, current_status: str) -> None:
        self.operation = operation
        self.current_status = current_status
        super().__init__(f"Cannot {operation} when the tournament is {current_status}.")


class TournamentNotReadyError(DomainError):
    """The tournament cannot start until specific problems are resolved."""

    def __init__(self, reasons: tuple[str, ...]) -> None:
        self.reasons = reasons
        details = "; ".join(reasons)
        super().__init__(f"Tournament is not ready to start: {details}.")
