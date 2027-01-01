import sqlite3

import pytest

from dornkirk.storage.errors import (
    InvalidTournamentFileError,
    MigrationError,
    UnsupportedSchemaError,
)
from dornkirk.storage.migrations import MIGRATIONS, Migration, apply_migrations

CUSTOM_MIGRATIONS = (
    Migration(
        version=1,
        name="create alpha",
        statements=("CREATE TABLE alpha (id INTEGER PRIMARY KEY)",),
    ),
    Migration(
        version=2,
        name="create beta",
        statements=("CREATE TABLE beta (id INTEGER PRIMARY KEY)",),
    ),
)


def _connection() -> sqlite3.Connection:
    return sqlite3.connect(":memory:", isolation_level=None)


def _tables(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(row[0]) for row in rows}


def _migration_versions(connection: sqlite3.Connection) -> list[int]:
    rows = connection.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    return [int(row[0]) for row in rows]


def test_migrations_apply_in_order_are_recorded_and_idempotent() -> None:
    connection = _connection()

    assert apply_migrations(connection, CUSTOM_MIGRATIONS) == 2
    assert apply_migrations(connection, CUSTOM_MIGRATIONS) == 2

    assert _migration_versions(connection) == [1, 2]
    names = connection.execute("SELECT name FROM schema_migrations ORDER BY version").fetchall()
    assert [row[0] for row in names] == ["create alpha", "create beta"]
    assert {"schema_migrations", "alpha", "beta"} <= _tables(connection)


def test_pending_migrations_upgrade_an_existing_database() -> None:
    connection = _connection()

    assert apply_migrations(connection, CUSTOM_MIGRATIONS[:1]) == 1
    assert apply_migrations(connection, CUSTOM_MIGRATIONS) == 2

    assert _migration_versions(connection) == [1, 2]
    assert {"alpha", "beta"} <= _tables(connection)


def test_failed_migration_rolls_back_ddl_and_is_not_recorded() -> None:
    connection = _connection()
    broken = (
        CUSTOM_MIGRATIONS[0],
        Migration(
            version=2,
            name="broken beta",
            statements=(
                "CREATE TABLE transient (id INTEGER PRIMARY KEY)",
                "INSERT INTO missing_table (id) VALUES (1)",
            ),
        ),
    )

    with pytest.raises(MigrationError) as exc_info:
        apply_migrations(connection, broken)

    assert exc_info.value.version == 2
    assert exc_info.value.name == "broken beta"
    assert _migration_versions(connection) == [1]
    assert "transient" not in _tables(connection)
    assert "beta" not in _tables(connection)

    repaired = (
        CUSTOM_MIGRATIONS[0],
        Migration(
            version=2,
            name="fixed beta",
            statements=("CREATE TABLE beta (id INTEGER PRIMARY KEY)",),
        ),
    )
    assert apply_migrations(connection, repaired) == 2
    assert _migration_versions(connection) == [1, 2]


def test_failed_v2_migration_rolls_back_schema_changes_and_history() -> None:
    connection = _connection()
    assert apply_migrations(connection, MIGRATIONS[:1]) == 1
    connection.execute("CREATE TABLE rounds (conflict INTEGER)")

    with pytest.raises(MigrationError) as exc_info:
        apply_migrations(connection, MIGRATIONS)

    assert exc_info.value.version == 2
    assert _migration_versions(connection) == [1]
    tournament_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(tournament)").fetchall()
    }
    player_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(players)").fetchall()
    }
    assert "default_bye_spread" not in tournament_columns
    assert "default_forfeit_spread" not in tournament_columns
    assert "status" not in player_columns
    tables = _tables(connection)
    assert "round_participants" not in tables
    assert "boards" not in tables
    assert "board_outcomes" not in tables
    assert "standalone_outcomes" not in tables
    assert [row[1] for row in connection.execute("PRAGMA table_info(rounds)").fetchall()] == [
        "conflict"
    ]

    connection.execute("DROP TABLE rounds")
    assert apply_migrations(connection, MIGRATIONS) == 6
    assert _migration_versions(connection) == [1, 2, 3, 4, 5, 6]
    tables = _tables(connection)
    assert {"rounds", "round_participants", "boards", "board_outcomes", "standalone_outcomes"} <= (
        tables
    )
    assert {
        "prepared_plan_players",
        "prepared_plan_divisions",
        "pairing_schedule",
    } <= tables
    round_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(rounds)").fetchall()
    }
    assert {
        "ruleset_identifier",
        "ruleset_version",
        "strategy_identifier",
        "strategy_version",
        "seed",
        "input_snapshot",
    } <= round_columns


def test_newer_schema_is_rejected() -> None:
    connection = _connection()
    apply_migrations(connection, CUSTOM_MIGRATIONS)

    with pytest.raises(UnsupportedSchemaError) as exc_info:
        apply_migrations(connection, CUSTOM_MIGRATIONS[:1])

    assert exc_info.value.found_version == 2
    assert exc_info.value.supported_version == 1
    assert _migration_versions(connection) == [1, 2]


def test_migration_definitions_must_be_consecutive_and_non_empty() -> None:
    connection = _connection()
    non_consecutive = (
        CUSTOM_MIGRATIONS[0],
        Migration(version=3, name="gap", statements=()),
    )

    with pytest.raises(ValueError, match="consecutively"):
        apply_migrations(connection, non_consecutive)
    with pytest.raises(ValueError, match="At least one"):
        apply_migrations(connection, ())

    assert "schema_migrations" not in _tables(connection)


def test_non_contiguous_recorded_history_is_rejected() -> None:
    connection = _connection()
    apply_migrations(connection, CUSTOM_MIGRATIONS)
    connection.execute("DELETE FROM schema_migrations WHERE version = 1")

    with pytest.raises(InvalidTournamentFileError, match="not contiguous"):
        apply_migrations(connection, CUSTOM_MIGRATIONS)
