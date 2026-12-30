"""Errors raised by tournament storage adapters."""

from pathlib import Path


class TournamentStorageError(Exception):
    """Base class for file, schema, and database errors."""


class TournamentFileNotFoundError(TournamentStorageError):
    """The requested tournament file does not exist."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"Tournament file not found: {path}")


class TournamentFileExistsError(TournamentStorageError):
    """Creation was asked to overwrite an existing file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"Tournament file already exists: {path}")


class InvalidTournamentFileError(TournamentStorageError):
    """The file is not a readable, internally consistent Dornkirk database."""


class UnsupportedSchemaError(TournamentStorageError):
    """The database was written by a newer schema than this application supports."""

    def __init__(self, found_version: int, supported_version: int) -> None:
        self.found_version = found_version
        self.supported_version = supported_version
        super().__init__(
            f"Tournament schema version {found_version} is newer than the "
            f"supported version {supported_version}."
        )


class MigrationError(TournamentStorageError):
    """A schema migration failed and was rolled back."""

    def __init__(self, version: int, name: str, reason: str) -> None:
        self.version = version
        self.name = name
        self.reason = reason
        super().__init__(f"Migration {version} ({name}) failed and was rolled back: {reason}")
