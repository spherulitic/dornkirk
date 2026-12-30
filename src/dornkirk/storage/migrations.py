"""SQLite schema migrations for Dornkirk tournament files."""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from dornkirk.storage.errors import (
    InvalidTournamentFileError,
    MigrationError,
    UnsupportedSchemaError,
)


@dataclass(frozen=True, slots=True)
class Migration:
    """One ordered schema change."""

    version: int
    name: str
    statements: tuple[str, ...]


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="initial tournament schema",
        statements=(
            """
            CREATE TABLE tournament (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                id TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL CHECK (length(trim(name)) > 0),
                ruleset_identifier TEXT NOT NULL
                    CHECK (length(trim(ruleset_identifier)) > 0),
                ruleset_version TEXT NOT NULL
                    CHECK (length(trim(ruleset_version)) > 0),
                planned_rounds INTEGER NOT NULL CHECK (planned_rounds > 0),
                status TEXT NOT NULL
                    CHECK (status IN ('setup', 'in_progress', 'completed')),
                state_version INTEGER NOT NULL CHECK (state_version > 0)
            )
            """,
            """
            CREATE TABLE divisions (
                id TEXT PRIMARY KEY,
                tournament_id TEXT NOT NULL
                    REFERENCES tournament(id) ON DELETE CASCADE,
                name TEXT NOT NULL CHECK (length(trim(name)) > 0),
                display_order INTEGER NOT NULL CHECK (display_order >= 0)
            )
            """,
            """
            CREATE UNIQUE INDEX divisions_tournament_name_nocase
                ON divisions (tournament_id, name COLLATE NOCASE)
            """,
            """
            CREATE TABLE players (
                id TEXT PRIMARY KEY,
                division_id TEXT NOT NULL
                    REFERENCES divisions(id) ON DELETE CASCADE,
                display_number INTEGER NOT NULL CHECK (display_number > 0),
                name TEXT NOT NULL CHECK (length(trim(name)) > 0),
                wespa_id TEXT
                    CHECK (wespa_id IS NULL OR length(trim(wespa_id)) > 0),
                rating INTEGER CHECK (rating IS NULL OR rating >= 0),
                country TEXT
                    CHECK (country IS NULL OR length(trim(country)) > 0),
                UNIQUE (division_id, display_number)
            )
            """,
            """
            CREATE UNIQUE INDEX players_wespa_id_unique
                ON players (wespa_id) WHERE wespa_id IS NOT NULL
            """,
            """
            CREATE TABLE audit_entries (
                version INTEGER PRIMARY KEY CHECK (version > 0),
                timestamp TEXT NOT NULL,
                operation TEXT NOT NULL CHECK (length(trim(operation)) > 0),
                actor_identifier TEXT NOT NULL
                    CHECK (length(trim(actor_identifier)) > 0),
                actor_display_name TEXT NOT NULL
                    CHECK (length(trim(actor_display_name)) > 0),
                source TEXT NOT NULL
                    CHECK (source IN ('human', 'automated', 'assistant')),
                details_json TEXT NOT NULL
            )
            """,
        ),
    ),
)


def _validate_sequence(migrations: Sequence[Migration]) -> None:
    if not migrations:
        raise ValueError("At least one migration is required.")
    for expected_version, migration in enumerate(migrations, start=1):
        if migration.version != expected_version:
            raise ValueError("Migrations must be numbered consecutively starting at 1.")
        if not migration.name.strip():
            raise ValueError("Migration names must not be empty.")


def _ensure_migration_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY CHECK (version > 0),
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )


def _applied_versions(connection: sqlite3.Connection) -> tuple[int, ...]:
    rows = connection.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    return tuple(int(row[0]) for row in rows)


def apply_migrations(
    connection: sqlite3.Connection,
    migrations: Sequence[Migration] = MIGRATIONS,
) -> int:
    """Apply pending migrations atomically and return the resulting schema version.

    The connection should be in autocommit mode, as used by the SQLite repository.
    """
    _validate_sequence(migrations)
    _ensure_migration_table(connection)
    applied = _applied_versions(connection)
    current_version = applied[-1] if applied else 0
    supported_version = migrations[-1].version

    if current_version > supported_version:
        raise UnsupportedSchemaError(current_version, supported_version)
    if applied != tuple(range(1, current_version + 1)):
        raise InvalidTournamentFileError("Tournament schema history is not contiguous.")

    for migration in migrations:
        if migration.version <= current_version:
            continue
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in migration.statements:
                connection.execute(statement)
            connection.execute(
                """
                INSERT INTO schema_migrations (version, name, applied_at)
                VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                """,
                (migration.version, migration.name),
            )
            connection.execute("COMMIT")
        except sqlite3.Error as exc:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise MigrationError(migration.version, migration.name, str(exc)) from exc
        current_version = migration.version

    return current_version
