"""Tournament persistence adapters (SQLite schema version 4).

E5 schedule as-of metadata is stored in the existing
``pairing_schedule.options_json`` column via a canonical
``$dornkirk_schedule_policy`` wrapper when present, keeping schema v4 and
existing migration data unchanged.
"""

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
