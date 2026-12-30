"""SQLite repository backed by one database file per tournament."""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Self
from uuid import UUID

from dornkirk.application.audit import (
    Actor,
    AuditDetails,
    AuditEntry,
    AuditValue,
    ChangeSource,
)
from dornkirk.application.errors import (
    RepositoryInvariantError,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
)
from dornkirk.application.repository import validate_create, validate_save
from dornkirk.domain import (
    Division,
    DivisionId,
    DomainError,
    Player,
    PlayerDetails,
    PlayerId,
    RulesetRef,
    Tournament,
    TournamentId,
    TournamentStatus,
)
from dornkirk.storage.errors import (
    InvalidTournamentFileError,
    TournamentFileExistsError,
    TournamentFileNotFoundError,
    TournamentStorageError,
)
from dornkirk.storage.migrations import MIGRATIONS, apply_migrations


def _configure_connection(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = DELETE")
    connection.execute("PRAGMA busy_timeout = 5000")


def _encode_details(entry: AuditEntry) -> str:
    return json.dumps(
        dict(entry.details),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _decode_details(raw: str) -> AuditDetails:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("audit details must be a JSON object")
    details: list[tuple[str, AuditValue]] = []
    for key, value in data.items():
        if not isinstance(key, str):
            raise ValueError("audit detail keys must be strings")
        converted: AuditValue
        if value is None or isinstance(value, (str, int, float, bool)):
            converted = value
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            converted = tuple(value)
        else:
            raise ValueError(f"unsupported audit detail value for {key!r}")
        details.append((key, converted))
    return tuple(details)


class SqliteTournamentRepository:
    """Persist one tournament and its audit trail in a single SQLite file."""

    def __init__(self, path: Path, connection: sqlite3.Connection) -> None:
        self._path = path
        self._connection = connection
        self._closed = False

    @property
    def path(self) -> Path:
        """Location of the tournament file."""
        return self._path

    @classmethod
    def create_file(cls, path: str | Path) -> Self:
        """Create a new, empty tournament file with the current schema."""
        file_path = Path(path)
        if file_path.exists():
            raise TournamentFileExistsError(file_path)
        if not file_path.parent.is_dir():
            raise TournamentStorageError(
                f"Parent directory does not exist for tournament file: {file_path}"
            )

        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(file_path, isolation_level=None)
            _configure_connection(connection)
            apply_migrations(connection, MIGRATIONS)
        except sqlite3.DatabaseError as exc:
            if connection is not None:
                connection.close()
            file_path.unlink(missing_ok=True)
            raise InvalidTournamentFileError(
                f"Could not create tournament file {file_path}: {exc}"
            ) from exc
        except BaseException:
            if connection is not None:
                connection.close()
            file_path.unlink(missing_ok=True)
            raise
        return cls(file_path, connection)

    @classmethod
    def open(cls, path: str | Path) -> Self:
        """Open an existing tournament file and apply any pending migrations."""
        file_path = Path(path)
        if not file_path.exists():
            raise TournamentFileNotFoundError(file_path)
        if not file_path.is_file():
            raise TournamentStorageError(f"Tournament path is not a file: {file_path}")

        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(file_path, isolation_level=None)
            _configure_connection(connection)
            rows = connection.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                """
            ).fetchall()
            tables = {str(row[0]) for row in rows}
            if "schema_migrations" not in tables:
                raise InvalidTournamentFileError(
                    f"File is not a Dornkirk tournament database: {file_path}"
                )
            apply_migrations(connection, MIGRATIONS)
        except sqlite3.DatabaseError as exc:
            if connection is not None:
                connection.close()
            raise InvalidTournamentFileError(
                f"Could not open tournament file {file_path}: {exc}"
            ) from exc
        except BaseException:
            if connection is not None:
                connection.close()
            raise
        return cls(file_path, connection)

    def close(self) -> None:
        """Close the database connection; calling this more than once is safe."""
        if not self._closed:
            self._connection.close()
            self._closed = True

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def create(self, tournament: Tournament, audit_entry: AuditEntry) -> None:
        """Atomically store the initial tournament state and its creation audit."""
        validate_create(tournament, audit_entry)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._connection.execute(
                    "SELECT 1 FROM tournament WHERE singleton = 1"
                ).fetchone()
                if existing is not None:
                    raise TournamentAlreadyExistsError
                self._insert_tournament(tournament)
                self._upsert_divisions(tournament)
                self._upsert_players(tournament)
                self._insert_audit(audit_entry)
                self._connection.execute("COMMIT")
            except BaseException:
                self._rollback()
                raise
        except sqlite3.DatabaseError as exc:
            raise TournamentStorageError(
                f"Could not create tournament in {self._path}: {exc}"
            ) from exc

    def get(self) -> Tournament:
        """Load the complete current tournament state."""
        try:
            self._connection.execute("BEGIN")
            try:
                return self._load_tournament()
            finally:
                self._rollback()
        except sqlite3.DatabaseError as exc:
            raise InvalidTournamentFileError(
                f"Could not read tournament from {self._path}: {exc}"
            ) from exc

    def save(
        self,
        tournament: Tournament,
        *,
        expected_version: int,
        audit_entry: AuditEntry,
    ) -> None:
        """Atomically save the next tournament version and its matching audit entry."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                current = self._load_tournament()
                validate_save(
                    current,
                    tournament,
                    expected_version=expected_version,
                    audit_entry=audit_entry,
                )
                self._update_tournament(tournament)
                self._delete_missing_children(current, tournament)
                self._upsert_divisions(tournament)
                self._upsert_players(tournament)
                self._insert_audit(audit_entry)
                self._connection.execute("COMMIT")
            except BaseException:
                self._rollback()
                raise
        except sqlite3.DatabaseError as exc:
            raise TournamentStorageError(
                f"Could not save tournament to {self._path}: {exc}"
            ) from exc

    def audit_history(self) -> tuple[AuditEntry, ...]:
        """Load all audit entries in ascending version order."""
        try:
            self._connection.execute("BEGIN")
            try:
                row = self._connection.execute(
                    "SELECT state_version FROM tournament WHERE singleton = 1"
                ).fetchone()
                if row is None:
                    raise TournamentNotFoundError
                expected_version = int(row[0])
                entries = self._load_audit_entries()
                if [entry.version for entry in entries] != list(range(1, expected_version + 1)):
                    raise InvalidTournamentFileError(
                        f"Audit history in {self._path} does not match tournament "
                        f"state version {expected_version}."
                    )
                return entries
            finally:
                self._rollback()
        except sqlite3.DatabaseError as exc:
            raise InvalidTournamentFileError(
                f"Could not read audit history from {self._path}: {exc}"
            ) from exc

    def _rollback(self) -> None:
        if self._connection.in_transaction:
            self._connection.execute("ROLLBACK")

    def _insert_tournament(self, tournament: Tournament) -> None:
        self._connection.execute(
            """
            INSERT INTO tournament (
                singleton, id, name, ruleset_identifier, ruleset_version,
                planned_rounds, status, state_version
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(tournament.id),
                tournament.name,
                tournament.ruleset.identifier,
                tournament.ruleset.version,
                tournament.planned_rounds,
                tournament.status.value,
                tournament.state_version,
            ),
        )

    def _update_tournament(self, tournament: Tournament) -> None:
        self._connection.execute(
            """
            UPDATE tournament
            SET name = ?, ruleset_identifier = ?, ruleset_version = ?,
                planned_rounds = ?, status = ?, state_version = ?
            WHERE singleton = 1
            """,
            (
                tournament.name,
                tournament.ruleset.identifier,
                tournament.ruleset.version,
                tournament.planned_rounds,
                tournament.status.value,
                tournament.state_version,
            ),
        )

    def _delete_missing_children(self, current: Tournament, updated: Tournament) -> None:
        new_player_ids = {
            str(player.id) for division in updated.divisions for player in division.players
        }
        for division in current.divisions:
            for player in division.players:
                if str(player.id) not in new_player_ids:
                    self._connection.execute("DELETE FROM players WHERE id = ?", (str(player.id),))

        new_division_ids = {str(division.id) for division in updated.divisions}
        for division in current.divisions:
            if str(division.id) not in new_division_ids:
                self._connection.execute("DELETE FROM divisions WHERE id = ?", (str(division.id),))

    def _upsert_divisions(self, tournament: Tournament) -> None:
        for display_order, division in enumerate(tournament.divisions):
            self._connection.execute(
                """
                INSERT INTO divisions (id, tournament_id, name, display_order)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    tournament_id = excluded.tournament_id,
                    name = excluded.name,
                    display_order = excluded.display_order
                """,
                (str(division.id), str(tournament.id), division.name, display_order),
            )

    def _upsert_players(self, tournament: Tournament) -> None:
        for division in tournament.divisions:
            for player in division.players:
                details = player.details
                self._connection.execute(
                    """
                    INSERT INTO players (
                        id, division_id, display_number, name, wespa_id, rating, country
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        division_id = excluded.division_id,
                        display_number = excluded.display_number,
                        name = excluded.name,
                        wespa_id = excluded.wespa_id,
                        rating = excluded.rating,
                        country = excluded.country
                    """,
                    (
                        str(player.id),
                        str(division.id),
                        player.display_number,
                        details.name,
                        details.wespa_id,
                        details.rating,
                        details.country,
                    ),
                )

    def _insert_audit(self, audit_entry: AuditEntry) -> None:
        try:
            details_json = _encode_details(audit_entry)
        except (TypeError, ValueError) as exc:
            raise RepositoryInvariantError(f"Audit details are not JSON-compatible: {exc}") from exc
        self._connection.execute(
            """
            INSERT INTO audit_entries (
                version, timestamp, operation, actor_identifier,
                actor_display_name, source, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_entry.version,
                audit_entry.timestamp.astimezone(UTC).isoformat(),
                audit_entry.operation,
                audit_entry.actor.identifier,
                audit_entry.actor.display_name,
                audit_entry.source.value,
                details_json,
            ),
        )

    def _load_tournament(self) -> Tournament:
        row = self._connection.execute(
            """
            SELECT id, name, ruleset_identifier, ruleset_version,
                   planned_rounds, status, state_version
            FROM tournament
            WHERE singleton = 1
            """
        ).fetchone()
        if row is None:
            raise TournamentNotFoundError

        division_rows = self._connection.execute(
            """
            SELECT id, name FROM divisions
            WHERE tournament_id = ?
            ORDER BY display_order ASC
            """,
            (str(row[0]),),
        ).fetchall()
        player_rows = self._connection.execute(
            """
            SELECT id, division_id, display_number, name, wespa_id, rating, country
            FROM players
            ORDER BY division_id ASC, display_number ASC
            """
        ).fetchall()

        try:
            players_by_division: dict[str, list[Player]] = {}
            for player_row in player_rows:
                division_key = str(player_row[1])
                details = PlayerDetails(
                    name=str(player_row[3]),
                    wespa_id=(None if player_row[4] is None else str(player_row[4])),
                    rating=None if player_row[5] is None else int(player_row[5]),
                    country=(None if player_row[6] is None else str(player_row[6])),
                )
                player = Player(
                    id=PlayerId(UUID(str(player_row[0]))),
                    display_number=int(player_row[2]),
                    details=details,
                )
                players_by_division.setdefault(division_key, []).append(player)

            divisions = tuple(
                Division(
                    id=DivisionId(UUID(str(division_row[0]))),
                    name=str(division_row[1]),
                    players=tuple(players_by_division.get(str(division_row[0]), ())),
                )
                for division_row in division_rows
            )
            return Tournament(
                id=TournamentId(UUID(str(row[0]))),
                name=str(row[1]),
                ruleset=RulesetRef(str(row[2]), str(row[3])),
                planned_rounds=int(row[4]),
                status=TournamentStatus(str(row[5])),
                state_version=int(row[6]),
                divisions=divisions,
            )
        except (DomainError, TypeError, ValueError) as exc:
            raise InvalidTournamentFileError(
                f"Tournament data in {self._path} is invalid: {exc}"
            ) from exc

    def _load_audit_entries(self) -> tuple[AuditEntry, ...]:
        rows = self._connection.execute(
            """
            SELECT version, timestamp, operation, actor_identifier,
                   actor_display_name, source, details_json
            FROM audit_entries
            ORDER BY version ASC
            """
        ).fetchall()
        try:
            return tuple(self._audit_entry_from_row(row) for row in rows)
        except (TypeError, ValueError) as exc:
            raise InvalidTournamentFileError(
                f"Audit history in {self._path} is invalid: {exc}"
            ) from exc

    @staticmethod
    def _audit_entry_from_row(row: tuple[object, ...]) -> AuditEntry:
        return AuditEntry(
            version=int(str(row[0])),
            timestamp=datetime.fromisoformat(str(row[1])),
            operation=str(row[2]),
            actor=Actor(identifier=str(row[3]), display_name=str(row[4])),
            source=ChangeSource(str(row[5])),
            details=_decode_details(str(row[6])),
        )
