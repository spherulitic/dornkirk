"""Errors raised by application and repository operations."""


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
