"""Tournament persistence adapters."""

from dornkirk.storage.errors import (
    InvalidTournamentFileError,
    MigrationError,
    TournamentFileExistsError,
    TournamentFileNotFoundError,
    TournamentStorageError,
    UnsupportedSchemaError,
)
from dornkirk.storage.sqlite import SqliteTournamentRepository

__all__ = [
    "InvalidTournamentFileError",
    "MigrationError",
    "SqliteTournamentRepository",
    "TournamentFileExistsError",
    "TournamentFileNotFoundError",
    "TournamentStorageError",
    "UnsupportedSchemaError",
]
