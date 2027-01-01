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
    Migration(
        version=2,
        name="rounds outcomes and player eligibility",
        statements=(
            """
            ALTER TABLE tournament
                ADD COLUMN default_bye_spread INTEGER NOT NULL DEFAULT 100
            """,
            """
            ALTER TABLE tournament
                ADD COLUMN default_forfeit_spread INTEGER NOT NULL DEFAULT -100
            """,
            """
            ALTER TABLE players
                ADD COLUMN status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'withdrawn'))
            """,
            """
            CREATE UNIQUE INDEX players_id_division
                ON players (id, division_id)
            """,
            """
            CREATE TABLE rounds (
                division_id TEXT NOT NULL
                    REFERENCES divisions(id) ON DELETE CASCADE,
                round_number INTEGER NOT NULL CHECK (round_number > 0),
                started INTEGER NOT NULL CHECK (started IN (0, 1)),
                PRIMARY KEY (division_id, round_number)
            )
            """,
            """
            CREATE TABLE round_participants (
                division_id TEXT NOT NULL,
                round_number INTEGER NOT NULL,
                player_id TEXT NOT NULL,
                PRIMARY KEY (division_id, round_number, player_id),
                FOREIGN KEY (division_id, round_number)
                    REFERENCES rounds(division_id, round_number) ON DELETE CASCADE,
                FOREIGN KEY (player_id, division_id)
                    REFERENCES players(id, division_id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TRIGGER round_participants_require_started
            BEFORE INSERT ON round_participants
            WHEN (
                SELECT started FROM rounds
                WHERE division_id = NEW.division_id AND round_number = NEW.round_number
            ) IS NOT 1
            BEGIN
                SELECT RAISE(ABORT, 'participants require a started round');
            END
            """,
            """
            CREATE TRIGGER rounds_keep_participants_when_started
            BEFORE UPDATE OF started ON rounds
            WHEN OLD.started = 1 AND NEW.started = 0 AND EXISTS (
                SELECT 1 FROM round_participants
                WHERE division_id = OLD.division_id AND round_number = OLD.round_number
            )
            BEGIN
                SELECT RAISE(ABORT, 'a started round with participants cannot become draft');
            END
            """,
            """
            CREATE TABLE boards (
                division_id TEXT NOT NULL,
                round_number INTEGER NOT NULL,
                board_number INTEGER NOT NULL CHECK (board_number > 0),
                player_1_id TEXT NOT NULL,
                player_2_id TEXT NOT NULL,
                first_player_id TEXT,
                PRIMARY KEY (division_id, round_number, board_number),
                FOREIGN KEY (division_id, round_number)
                    REFERENCES rounds(division_id, round_number) ON DELETE CASCADE,
                FOREIGN KEY (player_1_id, division_id)
                    REFERENCES players(id, division_id) ON DELETE CASCADE,
                FOREIGN KEY (player_2_id, division_id)
                    REFERENCES players(id, division_id) ON DELETE CASCADE,
                FOREIGN KEY (first_player_id, division_id)
                    REFERENCES players(id, division_id) ON DELETE CASCADE,
                CHECK (player_1_id <> player_2_id),
                CHECK (
                    first_player_id IS NULL
                    OR first_player_id IN (player_1_id, player_2_id)
                )
            )
            """,
            """
            CREATE TABLE board_outcomes (
                division_id TEXT NOT NULL,
                round_number INTEGER NOT NULL,
                board_number INTEGER NOT NULL,
                outcome_type TEXT NOT NULL
                    CHECK (outcome_type IN ('game', 'bye_forfeit')),
                score_1 INTEGER,
                score_2 INTEGER,
                bye_player_id TEXT,
                bye_spread INTEGER,
                forfeit_spread INTEGER,
                PRIMARY KEY (division_id, round_number, board_number),
                FOREIGN KEY (division_id, round_number, board_number)
                    REFERENCES boards(division_id, round_number, board_number)
                    ON DELETE CASCADE,
                FOREIGN KEY (bye_player_id, division_id)
                    REFERENCES players(id, division_id) ON DELETE CASCADE,
                CHECK (
                    (
                        outcome_type = 'game'
                        AND score_1 IS NOT NULL
                        AND score_2 IS NOT NULL
                        AND bye_player_id IS NULL
                        AND bye_spread IS NULL
                        AND forfeit_spread IS NULL
                    )
                    OR (
                        outcome_type = 'bye_forfeit'
                        AND score_1 IS NULL
                        AND score_2 IS NULL
                        AND bye_player_id IS NOT NULL
                        AND bye_spread IS NOT NULL
                        AND forfeit_spread IS NOT NULL
                    )
                )
            )
            """,
            """
            CREATE TRIGGER board_outcomes_require_started
            BEFORE INSERT ON board_outcomes
            WHEN (
                SELECT started FROM rounds
                WHERE division_id = NEW.division_id AND round_number = NEW.round_number
            ) IS NOT 1
            BEGIN
                SELECT RAISE(ABORT, 'board outcomes require a started round');
            END
            """,
            """
            CREATE TRIGGER board_outcomes_require_started_on_update
            BEFORE UPDATE ON board_outcomes
            WHEN (
                SELECT started FROM rounds
                WHERE division_id = NEW.division_id AND round_number = NEW.round_number
            ) IS NOT 1
            BEGIN
                SELECT RAISE(ABORT, 'board outcomes require a started round');
            END
            """,
            """
            CREATE TRIGGER board_outcomes_bye_player_on_board
            BEFORE INSERT ON board_outcomes
            WHEN NEW.outcome_type = 'bye_forfeit' AND NOT EXISTS (
                SELECT 1 FROM boards
                WHERE division_id = NEW.division_id
                    AND round_number = NEW.round_number
                    AND board_number = NEW.board_number
                    AND (player_1_id = NEW.bye_player_id OR player_2_id = NEW.bye_player_id)
            )
            BEGIN
                SELECT RAISE(ABORT, 'bye player must be on the board');
            END
            """,
            """
            CREATE TRIGGER board_outcomes_bye_player_on_board_on_update
            BEFORE UPDATE ON board_outcomes
            WHEN NEW.outcome_type = 'bye_forfeit' AND NOT EXISTS (
                SELECT 1 FROM boards
                WHERE division_id = NEW.division_id
                    AND round_number = NEW.round_number
                    AND board_number = NEW.board_number
                    AND (player_1_id = NEW.bye_player_id OR player_2_id = NEW.bye_player_id)
            )
            BEGIN
                SELECT RAISE(ABORT, 'bye player must be on the board');
            END
            """,
            """
            CREATE TABLE standalone_outcomes (
                division_id TEXT NOT NULL,
                round_number INTEGER NOT NULL,
                player_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('bye', 'forfeit')),
                spread INTEGER NOT NULL,
                PRIMARY KEY (division_id, round_number, player_id),
                FOREIGN KEY (division_id, round_number)
                    REFERENCES rounds(division_id, round_number) ON DELETE CASCADE,
                FOREIGN KEY (player_id, division_id)
                    REFERENCES players(id, division_id) ON DELETE CASCADE
            )
            """,
        ),
    ),
    Migration(
        version=3,
        name="round pairing provenance",
        statements=(
            "ALTER TABLE rounds ADD COLUMN ruleset_identifier TEXT",
            "ALTER TABLE rounds ADD COLUMN ruleset_version TEXT",
            "ALTER TABLE rounds ADD COLUMN strategy_identifier TEXT",
            "ALTER TABLE rounds ADD COLUMN strategy_version TEXT",
            "ALTER TABLE rounds ADD COLUMN seed INTEGER",
            """
            ALTER TABLE rounds ADD COLUMN input_snapshot TEXT
                CONSTRAINT rounds_pairing_provenance_all_or_none CHECK (
                    (
                        ruleset_identifier IS NULL
                        AND ruleset_version IS NULL
                        AND strategy_identifier IS NULL
                        AND strategy_version IS NULL
                        AND seed IS NULL
                        AND input_snapshot IS NULL
                    )
                    OR (
                        ruleset_identifier IS NOT NULL
                        AND length(trim(ruleset_identifier)) > 0
                        AND ruleset_version IS NOT NULL
                        AND length(trim(ruleset_version)) > 0
                        AND strategy_identifier IS NOT NULL
                        AND length(trim(strategy_identifier)) > 0
                        AND strategy_version IS NOT NULL
                        AND length(trim(strategy_version)) > 0
                        AND input_snapshot IS NOT NULL
                        AND length(trim(input_snapshot)) > 0
                        AND (seed IS NULL OR typeof(seed) = 'integer')
                    )
                )
            """,
        ),
    ),
    Migration(
        version=4,
        name="prepared plan provenance and pairing schedule",
        statements=(
            "ALTER TABLE tournament ADD COLUMN prepared_plan_version INTEGER",
            "ALTER TABLE tournament ADD COLUMN prepared_plan_json TEXT",
            """
            ALTER TABLE tournament ADD COLUMN prepared_plan_digest TEXT
                CONSTRAINT tournament_prepared_plan_all_or_none CHECK (
                    (
                        prepared_plan_version IS NULL
                        AND prepared_plan_json IS NULL
                        AND prepared_plan_digest IS NULL
                    )
                    OR (
                        typeof(prepared_plan_version) = 'integer'
                        AND prepared_plan_version > 0
                        AND typeof(prepared_plan_json) = 'text'
                        AND length(trim(prepared_plan_json)) > 0
                        AND json_valid(prepared_plan_json)
                        AND substr(ltrim(prepared_plan_json), 1, 1) = '{'
                        AND typeof(prepared_plan_digest) = 'text'
                        AND length(prepared_plan_digest) = 64
                        AND prepared_plan_digest NOT GLOB '*[^0-9a-f]*'
                    )
                )
            """,
            """
            CREATE TABLE prepared_plan_players (
                tournament_id TEXT NOT NULL
                    REFERENCES tournament(id) ON DELETE CASCADE,
                player_key TEXT NOT NULL CHECK (length(trim(player_key)) > 0),
                player_id TEXT NOT NULL CHECK (length(trim(player_id)) > 0),
                PRIMARY KEY (tournament_id, player_key)
            )
            """,
            """
            CREATE UNIQUE INDEX prepared_plan_players_player_unique
                ON prepared_plan_players (tournament_id, player_id)
            """,
            """
            CREATE TABLE prepared_plan_divisions (
                tournament_id TEXT NOT NULL
                    REFERENCES tournament(id) ON DELETE CASCADE,
                division_key TEXT NOT NULL CHECK (length(trim(division_key)) > 0),
                division_id TEXT NOT NULL CHECK (length(trim(division_id)) > 0),
                PRIMARY KEY (tournament_id, division_key)
            )
            """,
            """
            CREATE UNIQUE INDEX prepared_plan_divisions_division_unique
                ON prepared_plan_divisions (tournament_id, division_id)
            """,
            """
            CREATE TRIGGER prepared_plan_players_require_plan
            BEFORE INSERT ON prepared_plan_players
            WHEN (
                SELECT prepared_plan_version FROM tournament WHERE id = NEW.tournament_id
            ) IS NULL
            BEGIN
                SELECT RAISE(ABORT, 'prepared plan players require a prepared plan');
            END
            """,
            """
            CREATE TRIGGER prepared_plan_players_require_plan_on_update
            BEFORE UPDATE ON prepared_plan_players
            WHEN (
                SELECT prepared_plan_version FROM tournament WHERE id = NEW.tournament_id
            ) IS NULL
            BEGIN
                SELECT RAISE(ABORT, 'prepared plan players require a prepared plan');
            END
            """,
            """
            CREATE TRIGGER prepared_plan_divisions_require_plan
            BEFORE INSERT ON prepared_plan_divisions
            WHEN (
                SELECT prepared_plan_version FROM tournament WHERE id = NEW.tournament_id
            ) IS NULL
            BEGIN
                SELECT RAISE(ABORT, 'prepared plan divisions require a prepared plan');
            END
            """,
            """
            CREATE TRIGGER prepared_plan_divisions_require_plan_on_update
            BEFORE UPDATE ON prepared_plan_divisions
            WHEN (
                SELECT prepared_plan_version FROM tournament WHERE id = NEW.tournament_id
            ) IS NULL
            BEGIN
                SELECT RAISE(ABORT, 'prepared plan divisions require a prepared plan');
            END
            """,
            """
            CREATE TRIGGER tournament_prepared_plan_clear_guard
            BEFORE UPDATE OF prepared_plan_version, prepared_plan_json, prepared_plan_digest
            ON tournament
            WHEN NEW.prepared_plan_version IS NULL AND (
                EXISTS (
                    SELECT 1 FROM prepared_plan_players
                    WHERE tournament_id = NEW.id
                )
                OR EXISTS (
                    SELECT 1 FROM prepared_plan_divisions
                    WHERE tournament_id = NEW.id
                )
            )
            BEGIN
                SELECT RAISE(ABORT, 'prepared plan metadata cannot clear while mapping rows exist');
            END
            """,
            """
            CREATE TABLE pairing_schedule (
                division_id TEXT NOT NULL
                    REFERENCES divisions(id) ON DELETE CASCADE,
                round_number INTEGER NOT NULL
                    CHECK (typeof(round_number) = 'integer' AND round_number > 0),
                strategy_identifier TEXT NOT NULL
                    CHECK (length(trim(strategy_identifier)) > 0),
                strategy_version TEXT NOT NULL
                    CHECK (length(trim(strategy_version)) > 0),
                options_json TEXT NOT NULL CHECK (
                    length(trim(options_json)) > 0
                    AND json_valid(options_json)
                    AND substr(ltrim(options_json), 1, 1) = '{'
                ),
                PRIMARY KEY (division_id, round_number)
            )
            """,
        ),
    ),
    Migration(
        version=5,
        name="WESPA player validation provenance",
        statements=(
            """
            ALTER TABLE players
                ADD COLUMN wespa_validation_status TEXT NOT NULL DEFAULT 'unverified'
                    CHECK (wespa_validation_status IN ('unverified', 'verified', 'confirmed_new'))
            """,
            """
            ALTER TABLE players
                ADD COLUMN wespa_source_url TEXT
                    CHECK (wespa_source_url IS NULL OR length(trim(wespa_source_url)) > 0)
            """,
            """
            ALTER TABLE players
                ADD COLUMN wespa_retrieved_at TEXT
                    CHECK (wespa_retrieved_at IS NULL OR length(trim(wespa_retrieved_at)) > 0)
            """,
            """
            ALTER TABLE players
                ADD COLUMN wespa_snapshot_digest TEXT
                    CHECK (
                        wespa_snapshot_digest IS NULL
                        OR (
                            length(wespa_snapshot_digest) = 64
                            AND wespa_snapshot_digest NOT GLOB '*[^0-9a-f]*'
                        )
                    )
            """,
            """
            CREATE TRIGGER players_wespa_validation_consistent_insert
            BEFORE INSERT ON players
            WHEN (
                (
                    NEW.wespa_validation_status = 'verified'
                    AND (
                        NEW.wespa_id IS NULL
                        OR NEW.wespa_source_url IS NULL
                        OR NEW.wespa_retrieved_at IS NULL
                        OR NEW.wespa_snapshot_digest IS NULL
                    )
                )
                OR (
                    NEW.wespa_validation_status IN ('unverified', 'confirmed_new')
                    AND (
                        NEW.wespa_source_url IS NOT NULL
                        OR NEW.wespa_retrieved_at IS NOT NULL
                        OR NEW.wespa_snapshot_digest IS NOT NULL
                    )
                )
                OR (
                    NEW.wespa_validation_status = 'confirmed_new'
                    AND NEW.wespa_id IS NOT NULL
                )
            )
            BEGIN
                SELECT RAISE(ABORT, 'inconsistent WESPA player validation metadata');
            END
            """,
            """
            CREATE TRIGGER players_wespa_validation_consistent_update
            BEFORE UPDATE ON players
            WHEN (
                (
                    NEW.wespa_validation_status = 'verified'
                    AND (
                        NEW.wespa_id IS NULL
                        OR NEW.wespa_source_url IS NULL
                        OR NEW.wespa_retrieved_at IS NULL
                        OR NEW.wespa_snapshot_digest IS NULL
                    )
                )
                OR (
                    NEW.wespa_validation_status IN ('unverified', 'confirmed_new')
                    AND (
                        NEW.wespa_source_url IS NOT NULL
                        OR NEW.wespa_retrieved_at IS NOT NULL
                        OR NEW.wespa_snapshot_digest IS NOT NULL
                    )
                )
                OR (
                    NEW.wespa_validation_status = 'confirmed_new'
                    AND NEW.wespa_id IS NOT NULL
                )
            )
            BEGIN
                SELECT RAISE(ABORT, 'inconsistent WESPA player validation metadata');
            END
            """,
        ),
    ),
    Migration(
        version=6,
        name="fixed player board assignments",
        statements=(
            """
            ALTER TABLE players
                ADD COLUMN fixed_board_number INTEGER
                    CHECK (fixed_board_number IS NULL OR fixed_board_number > 0)
            """,
            """
            CREATE UNIQUE INDEX players_active_fixed_board_unique
                ON players (division_id, fixed_board_number)
                WHERE fixed_board_number IS NOT NULL AND status = 'active'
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
