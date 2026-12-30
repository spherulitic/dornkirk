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


class TournamentNotInProgressError(DomainError):
    """A round or event-day change was attempted outside an active tournament."""

    def __init__(self, operation: str, current_status: str) -> None:
        self.operation = operation
        self.current_status = current_status
        super().__init__(f"Cannot {operation} when the tournament is {current_status}.")


class TournamentNotCompletableError(DomainError):
    """The tournament cannot complete until every planned round is completed."""

    def __init__(self, reasons: tuple[str, ...]) -> None:
        self.reasons = reasons
        details = "; ".join(reasons)
        super().__init__(f"Tournament is not ready to complete: {details}.")


class RoundNotFoundError(NotFoundError):
    """The requested round does not exist in a division."""

    def __init__(self, division_id: DivisionId, round_number: int) -> None:
        self.division_id = division_id
        self.round_number = round_number
        super().__init__(f"Round {round_number} was not found in division {division_id}.")


class BoardNotFoundError(NotFoundError):
    """The requested board does not exist in a round."""

    def __init__(self, division_id: DivisionId, round_number: int, board_number: int) -> None:
        self.division_id = division_id
        self.round_number = round_number
        self.board_number = board_number
        super().__init__(
            f"Board {board_number} was not found in round {round_number} of division {division_id}."
        )


class RoundStateError(DomainError):
    """An operation is not permitted in the round's current derived status."""

    def __init__(self, action: str, round_number: int, current_status: str) -> None:
        self.action = action
        self.round_number = round_number
        self.current_status = current_status
        super().__init__(f"Cannot {action} in round {round_number} while it is {current_status}.")


class RoundNotReadyError(DomainError):
    """A draft round does not cover the active roster and cannot start."""

    def __init__(self, round_number: int, reasons: tuple[str, ...]) -> None:
        self.round_number = round_number
        self.reasons = reasons
        details = "; ".join(reasons)
        super().__init__(f"Round {round_number} is not ready to start: {details}.")


class PlayerNotActiveError(DomainError):
    """A withdrawn player cannot be assigned to a new or repaired entry."""

    def __init__(self, player_id: PlayerId) -> None:
        self.player_id = player_id
        super().__init__(f"Player {player_id} is not active.")


class PlayerStatusError(DomainError):
    """A player is already in the requested eligibility status."""

    def __init__(self, identifier: PlayerId, action: str) -> None:
        self.player_id = identifier
        self.action = action
        super().__init__(f"Cannot {action} player {identifier}.")


class CompletedGameLockedError(DomainError):
    """A recorded actual game's board identity cannot be changed or removed."""

    def __init__(self, board_number: int) -> None:
        self.board_number = board_number
        super().__init__(
            f"Board {board_number} contains a completed game and its pairing "
            "cannot be changed or removed."
        )
