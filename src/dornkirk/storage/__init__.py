"""Tournament persistence adapters (SQLite schema version 6).

Schema v6 adds fixed player board assignments. Schema v5 added durable WESPA
player-validation state. E5 schedule as-of
metadata remains stored in the ``pairing_schedule.options_json`` column via the
canonical ``$dornkirk_schedule_policy`` wrapper introduced under v4.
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
