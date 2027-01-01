"""SQLite repository backed by one database file per tournament."""

import json
import sqlite3
import threading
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
    Board,
    BoardOutcome,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    DivisionPairingSchedule,
    DomainError,
    GameOutcome,
    PairingProvenance,
    Player,
    PlayerDetails,
    PlayerId,
    PlayerStatus,
    PreparedPlan,
    Round,
    RoundPairingPolicy,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentStatus,
    WespaValidation,
    WespaValidationStatus,
    decode_schedule_policy_options,
    encode_schedule_policy_options,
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


def _require_integer(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    return value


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
        self._lock = threading.RLock()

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
            connection = sqlite3.connect(file_path, isolation_level=None, check_same_thread=False)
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
            connection = sqlite3.connect(file_path, isolation_level=None, check_same_thread=False)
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
        with self._lock:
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
        with self._lock:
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
                    self._sync_rounds(tournament)
                    self._sync_schedule(tournament)
                    self._sync_prepared_plan(tournament)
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
        with self._lock:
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
        with self._lock:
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
                    if tournament.prepared_plan is None:
                        self._delete_plan_mapping_rows(tournament.id)
                    self._update_tournament(tournament)
                    self._upsert_divisions(tournament)
                    self._upsert_players(tournament)
                    self._sync_rounds(tournament)
                    self._sync_schedule(tournament)
                    self._sync_prepared_plan(tournament)
                    self._delete_missing_children(current, tournament)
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
        with self._lock:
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

    @staticmethod
    def _prepared_plan_values(
        tournament: Tournament,
    ) -> tuple[int | None, str | None, str | None]:
        prepared = tournament.prepared_plan
        if prepared is None:
            return (None, None, None)
        return (prepared.plan_version, prepared.canonical_json, prepared.digest)

    def _insert_tournament(self, tournament: Tournament) -> None:
        plan_version, plan_json, plan_digest = self._prepared_plan_values(tournament)
        self._connection.execute(
            """
            INSERT INTO tournament (
                singleton, id, name, ruleset_identifier, ruleset_version,
                planned_rounds, status, state_version,
                default_bye_spread, default_forfeit_spread,
                prepared_plan_version, prepared_plan_json, prepared_plan_digest
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(tournament.id),
                tournament.name,
                tournament.ruleset.identifier,
                tournament.ruleset.version,
                tournament.planned_rounds,
                tournament.status.value,
                tournament.state_version,
                tournament.default_bye_spread,
                tournament.default_forfeit_spread,
                plan_version,
                plan_json,
                plan_digest,
            ),
        )

    def _update_tournament(self, tournament: Tournament) -> None:
        plan_version, plan_json, plan_digest = self._prepared_plan_values(tournament)
        self._connection.execute(
            """
            UPDATE tournament
            SET name = ?, ruleset_identifier = ?, ruleset_version = ?,
                planned_rounds = ?, status = ?, state_version = ?,
                default_bye_spread = ?, default_forfeit_spread = ?,
                prepared_plan_version = ?, prepared_plan_json = ?,
                prepared_plan_digest = ?
            WHERE singleton = 1
            """,
            (
                tournament.name,
                tournament.ruleset.identifier,
                tournament.ruleset.version,
                tournament.planned_rounds,
                tournament.status.value,
                tournament.state_version,
                tournament.default_bye_spread,
                tournament.default_forfeit_spread,
                plan_version,
                plan_json,
                plan_digest,
            ),
        )

    def _delete_plan_mapping_rows(self, tournament_id: TournamentId) -> None:
        self._connection.execute(
            "DELETE FROM prepared_plan_players WHERE tournament_id = ?",
            (str(tournament_id),),
        )
        self._connection.execute(
            "DELETE FROM prepared_plan_divisions WHERE tournament_id = ?",
            (str(tournament_id),),
        )

    def _sync_prepared_plan(self, tournament: Tournament) -> None:
        prepared = tournament.prepared_plan
        if prepared is None:
            self._delete_plan_mapping_rows(tournament.id)
            return
        tournament_key = str(tournament.id)
        existing_players = {
            str(row[0])
            for row in self._connection.execute(
                "SELECT player_key FROM prepared_plan_players WHERE tournament_id = ?",
                (tournament_key,),
            ).fetchall()
        }
        desired_players = {
            key: str(player_id) for key, player_id in prepared.player_ids_by_key.items()
        }
        for player_key in sorted(existing_players - set(desired_players)):
            self._connection.execute(
                "DELETE FROM prepared_plan_players WHERE tournament_id = ? AND player_key = ?",
                (tournament_key, player_key),
            )
        for player_key in sorted(desired_players):
            self._connection.execute(
                """
                INSERT INTO prepared_plan_players (tournament_id, player_key, player_id)
                VALUES (?, ?, ?)
                ON CONFLICT(tournament_id, player_key) DO UPDATE SET
                    player_id = excluded.player_id
                """,
                (tournament_key, player_key, desired_players[player_key]),
            )

        existing_divisions = {
            str(row[0])
            for row in self._connection.execute(
                "SELECT division_key FROM prepared_plan_divisions WHERE tournament_id = ?",
                (tournament_key,),
            ).fetchall()
        }
        desired_divisions = {
            key: str(division_id) for key, division_id in prepared.division_ids_by_key.items()
        }
        for division_key in sorted(existing_divisions - set(desired_divisions)):
            self._connection.execute(
                "DELETE FROM prepared_plan_divisions WHERE tournament_id = ? AND division_key = ?",
                (tournament_key, division_key),
            )
        for division_key in sorted(desired_divisions):
            self._connection.execute(
                """
                INSERT INTO prepared_plan_divisions (tournament_id, division_key, division_id)
                VALUES (?, ?, ?)
                ON CONFLICT(tournament_id, division_key) DO UPDATE SET
                    division_id = excluded.division_id
                """,
                (tournament_key, division_key, desired_divisions[division_key]),
            )

    def _sync_schedule(self, tournament: Tournament) -> None:
        desired: dict[tuple[str, int], RoundPairingPolicy] = {}
        for schedule in tournament.pairing_schedule:
            for policy in schedule.rounds:
                desired[(str(schedule.division_id), policy.round_number)] = policy
        existing = {
            (str(row[0]), int(row[1]))
            for row in self._connection.execute(
                "SELECT division_id, round_number FROM pairing_schedule"
            ).fetchall()
        }
        for division_id, round_number in sorted(existing - set(desired)):
            self._connection.execute(
                "DELETE FROM pairing_schedule WHERE division_id = ? AND round_number = ?",
                (division_id, round_number),
            )
        for (division_id, round_number), policy in sorted(desired.items()):
            self._connection.execute(
                """
                INSERT INTO pairing_schedule (
                    division_id, round_number,
                    strategy_identifier, strategy_version, options_json
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(division_id, round_number) DO UPDATE SET
                    strategy_identifier = excluded.strategy_identifier,
                    strategy_version = excluded.strategy_version,
                    options_json = excluded.options_json
                """,
                (
                    division_id,
                    round_number,
                    policy.strategy_identifier,
                    policy.strategy_version,
                    encode_schedule_policy_options(
                        policy.options_json,
                        policy.as_of_round,
                    ),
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
                        id, division_id, display_number, name, wespa_id, rating, country, status,
                        wespa_validation_status, wespa_source_url, wespa_retrieved_at,
                        wespa_snapshot_digest, fixed_board_number
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        division_id = excluded.division_id,
                        display_number = excluded.display_number,
                        name = excluded.name,
                        wespa_id = excluded.wespa_id,
                        rating = excluded.rating,
                        country = excluded.country,
                        status = excluded.status,
                        wespa_validation_status = excluded.wespa_validation_status,
                        wespa_source_url = excluded.wespa_source_url,
                        wespa_retrieved_at = excluded.wespa_retrieved_at,
                        wespa_snapshot_digest = excluded.wespa_snapshot_digest,
                        fixed_board_number = excluded.fixed_board_number
                    """,
                    (
                        str(player.id),
                        str(division.id),
                        player.display_number,
                        details.name,
                        details.wespa_id,
                        details.rating,
                        details.country,
                        player.status.value,
                        details.wespa_validation.status.value,
                        details.wespa_validation.source_url,
                        (
                            None
                            if details.wespa_validation.retrieved_at is None
                            else details.wespa_validation.retrieved_at.isoformat()
                        ),
                        details.wespa_validation.snapshot_digest,
                        player.fixed_board_number,
                    ),
                )

    def _sync_rounds(self, tournament: Tournament) -> None:
        updated_round_keys = {
            (str(division.id), round_.number)
            for division in tournament.divisions
            for round_ in division.rounds
        }
        existing_round_keys = {
            (str(row[0]), int(row[1]))
            for row in self._connection.execute(
                "SELECT division_id, round_number FROM rounds"
            ).fetchall()
        }
        for division_id, round_number in sorted(existing_round_keys - updated_round_keys):
            self._connection.execute(
                "DELETE FROM rounds WHERE division_id = ? AND round_number = ?",
                (division_id, round_number),
            )

        for division in tournament.divisions:
            for round_ in division.rounds:
                self._sync_round(str(division.id), round_)

    def _sync_round(self, division_id: str, round_: Round) -> None:
        existing_participants = {
            str(row[0])
            for row in self._connection.execute(
                """
                SELECT player_id FROM round_participants
                WHERE division_id = ? AND round_number = ?
                """,
                (division_id, round_.number),
            ).fetchall()
        }
        desired_participants = (
            set()
            if round_.participants is None
            else {str(player_id) for player_id in round_.participants}
        )
        for player_id in sorted(existing_participants - desired_participants):
            self._connection.execute(
                """
                DELETE FROM round_participants
                WHERE division_id = ? AND round_number = ? AND player_id = ?
                """,
                (division_id, round_.number, player_id),
            )

        provenance = round_.pairing_provenance
        if provenance is None:
            provenance_values: tuple[str | int | None, ...] = (
                None,
                None,
                None,
                None,
                None,
                None,
            )
        else:
            provenance_values = (
                provenance.ruleset.identifier,
                provenance.ruleset.version,
                provenance.strategy_identifier,
                provenance.strategy_version,
                provenance.seed,
                provenance.input_snapshot,
            )
        self._connection.execute(
            """
            INSERT INTO rounds (
                division_id, round_number, started,
                ruleset_identifier, ruleset_version,
                strategy_identifier, strategy_version, seed, input_snapshot
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(division_id, round_number) DO UPDATE SET
                started = excluded.started,
                ruleset_identifier = excluded.ruleset_identifier,
                ruleset_version = excluded.ruleset_version,
                strategy_identifier = excluded.strategy_identifier,
                strategy_version = excluded.strategy_version,
                seed = excluded.seed,
                input_snapshot = excluded.input_snapshot
            """,
            (
                division_id,
                round_.number,
                0 if round_.participants is None else 1,
                *provenance_values,
            ),
        )
        for player_id in sorted(desired_participants - existing_participants):
            self._connection.execute(
                """
                INSERT INTO round_participants (division_id, round_number, player_id)
                VALUES (?, ?, ?)
                """,
                (division_id, round_.number, player_id),
            )

        desired_standalone = {
            str(outcome.player_id): outcome for outcome in round_.standalone_outcomes
        }
        existing_standalone = {
            str(row[0])
            for row in self._connection.execute(
                """
                SELECT player_id FROM standalone_outcomes
                WHERE division_id = ? AND round_number = ?
                """,
                (division_id, round_.number),
            ).fetchall()
        }
        for player_id in sorted(existing_standalone - set(desired_standalone)):
            self._connection.execute(
                """
                DELETE FROM standalone_outcomes
                WHERE division_id = ? AND round_number = ? AND player_id = ?
                """,
                (division_id, round_.number, player_id),
            )
        for player_id in sorted(desired_standalone):
            standalone_outcome = desired_standalone[player_id]
            self._connection.execute(
                """
                INSERT INTO standalone_outcomes (
                    division_id, round_number, player_id, kind, spread
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(division_id, round_number, player_id) DO UPDATE SET
                    kind = excluded.kind,
                    spread = excluded.spread
                """,
                (
                    division_id,
                    round_.number,
                    str(standalone_outcome.player_id),
                    standalone_outcome.kind.value,
                    standalone_outcome.spread,
                ),
            )

        desired_boards = {board.number: board for board in round_.boards}
        existing_boards = {
            int(row[0])
            for row in self._connection.execute(
                """
                SELECT board_number FROM boards
                WHERE division_id = ? AND round_number = ?
                """,
                (division_id, round_.number),
            ).fetchall()
        }
        for board_number in sorted(existing_boards - set(desired_boards)):
            self._connection.execute(
                """
                DELETE FROM boards
                WHERE division_id = ? AND round_number = ? AND board_number = ?
                """,
                (division_id, round_.number, board_number),
            )
        for board_number in sorted(desired_boards):
            board = desired_boards[board_number]
            self._connection.execute(
                """
                INSERT INTO boards (
                    division_id, round_number, board_number,
                    player_1_id, player_2_id, first_player_id
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(division_id, round_number, board_number) DO UPDATE SET
                    player_1_id = excluded.player_1_id,
                    player_2_id = excluded.player_2_id,
                    first_player_id = excluded.first_player_id
                """,
                (
                    division_id,
                    round_.number,
                    board.number,
                    str(board.players[0]),
                    str(board.players[1]),
                    None if board.first_player_id is None else str(board.first_player_id),
                ),
            )

        desired_board_outcomes: dict[int, BoardOutcome] = {}
        for board in round_.boards:
            if board.outcome is not None:
                desired_board_outcomes[board.number] = board.outcome
        existing_board_outcomes = {
            int(row[0])
            for row in self._connection.execute(
                """
                SELECT board_number FROM board_outcomes
                WHERE division_id = ? AND round_number = ?
                """,
                (division_id, round_.number),
            ).fetchall()
        }
        for board_number in sorted(existing_board_outcomes - set(desired_board_outcomes)):
            self._connection.execute(
                """
                DELETE FROM board_outcomes
                WHERE division_id = ? AND round_number = ? AND board_number = ?
                """,
                (division_id, round_.number, board_number),
            )
        for board_number in sorted(desired_board_outcomes):
            board_outcome = desired_board_outcomes[board_number]
            if isinstance(board_outcome, GameOutcome):
                outcome_type = "game"
                score_1: int | None = board_outcome.score_1
                score_2: int | None = board_outcome.score_2
                bye_player_id: str | None = None
                bye_spread: int | None = None
                forfeit_spread: int | None = None
            else:
                outcome_type = "bye_forfeit"
                score_1 = None
                score_2 = None
                bye_player_id = str(board_outcome.bye_player_id)
                bye_spread = board_outcome.bye_spread
                forfeit_spread = board_outcome.forfeit_spread
            self._connection.execute(
                """
                INSERT INTO board_outcomes (
                    division_id, round_number, board_number, outcome_type,
                    score_1, score_2, bye_player_id, bye_spread, forfeit_spread
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(division_id, round_number, board_number) DO UPDATE SET
                    outcome_type = excluded.outcome_type,
                    score_1 = excluded.score_1,
                    score_2 = excluded.score_2,
                    bye_player_id = excluded.bye_player_id,
                    bye_spread = excluded.bye_spread,
                    forfeit_spread = excluded.forfeit_spread
                """,
                (
                    division_id,
                    round_.number,
                    board_number,
                    outcome_type,
                    score_1,
                    score_2,
                    bye_player_id,
                    bye_spread,
                    forfeit_spread,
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
                   planned_rounds, status, state_version,
                   default_bye_spread, default_forfeit_spread,
                   prepared_plan_version, prepared_plan_json, prepared_plan_digest
            FROM tournament
            WHERE singleton = 1
            """
        ).fetchone()
        if row is None:
            raise TournamentNotFoundError

        tournament_key = str(row[0])
        plan_player_rows = self._connection.execute(
            """
            SELECT tournament_id, player_key, player_id
            FROM prepared_plan_players
            ORDER BY tournament_id ASC, player_key ASC
            """
        ).fetchall()
        plan_division_rows = self._connection.execute(
            """
            SELECT tournament_id, division_key, division_id
            FROM prepared_plan_divisions
            ORDER BY tournament_id ASC, division_key ASC
            """
        ).fetchall()
        schedule_rows = self._connection.execute(
            """
            SELECT division_id, round_number,
                   strategy_identifier, strategy_version, options_json
            FROM pairing_schedule
            ORDER BY division_id ASC, round_number ASC
            """
        ).fetchall()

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
            SELECT id, division_id, display_number, name, wespa_id, rating, country, status,
                   wespa_validation_status, wespa_source_url, wespa_retrieved_at,
                   wespa_snapshot_digest, fixed_board_number
            FROM players
            ORDER BY division_id ASC, display_number ASC
            """
        ).fetchall()
        round_rows = self._connection.execute(
            """
            SELECT division_id, round_number, started,
                   ruleset_identifier, ruleset_version,
                   strategy_identifier, strategy_version, seed, input_snapshot
            FROM rounds
            ORDER BY division_id ASC, round_number ASC
            """
        ).fetchall()
        participant_rows = self._connection.execute(
            """
            SELECT division_id, round_number, player_id
            FROM round_participants
            ORDER BY division_id ASC, round_number ASC, player_id ASC
            """
        ).fetchall()
        board_rows = self._connection.execute(
            """
            SELECT division_id, round_number, board_number,
                   player_1_id, player_2_id, first_player_id
            FROM boards
            ORDER BY division_id ASC, round_number ASC, board_number ASC
            """
        ).fetchall()
        board_outcome_rows = self._connection.execute(
            """
            SELECT division_id, round_number, board_number, outcome_type,
                   score_1, score_2, bye_player_id, bye_spread, forfeit_spread
            FROM board_outcomes
            ORDER BY division_id ASC, round_number ASC, board_number ASC
            """
        ).fetchall()
        standalone_rows = self._connection.execute(
            """
            SELECT division_id, round_number, player_id, kind, spread
            FROM standalone_outcomes
            ORDER BY division_id ASC, round_number ASC, player_id ASC
            """
        ).fetchall()

        try:
            division_ids = {str(division_row[0]) for division_row in division_rows}
            players_by_division: dict[str, list[Player]] = {}
            for player_row in player_rows:
                division_key = str(player_row[1])
                if division_key not in division_ids:
                    raise ValueError(f"player references unknown division {division_key}")
                retrieved_at = (
                    None if player_row[10] is None else datetime.fromisoformat(str(player_row[10]))
                )
                validation = WespaValidation(
                    status=WespaValidationStatus(str(player_row[8])),
                    source_url=(None if player_row[9] is None else str(player_row[9])),
                    retrieved_at=retrieved_at,
                    snapshot_digest=(None if player_row[11] is None else str(player_row[11])),
                )
                details = PlayerDetails(
                    name=str(player_row[3]),
                    wespa_id=(None if player_row[4] is None else str(player_row[4])),
                    rating=None if player_row[5] is None else int(player_row[5]),
                    country=(None if player_row[6] is None else str(player_row[6])),
                    wespa_validation=validation,
                )
                player = Player(
                    id=PlayerId(UUID(str(player_row[0]))),
                    display_number=int(player_row[2]),
                    details=details,
                    status=PlayerStatus(str(player_row[7])),
                    fixed_board_number=(None if player_row[12] is None else int(player_row[12])),
                )
                players_by_division.setdefault(division_key, []).append(player)

            round_started: dict[tuple[str, int], bool] = {}
            participants_by_round: dict[tuple[str, int], list[PlayerId]] = {}
            pairing_provenance_by_round: dict[tuple[str, int], PairingProvenance | None] = {}
            for round_row in round_rows:
                division_key = str(round_row[0])
                if division_key not in division_ids:
                    raise ValueError(f"round references unknown division {division_key}")
                key = (
                    division_key,
                    _require_integer(round_row[1], "round_number"),
                )
                started_value = _require_integer(round_row[2], "started")
                if started_value not in (0, 1):
                    raise ValueError(f"round {key} has invalid started value {started_value}")
                round_started[key] = started_value == 1
                participants_by_round[key] = []
                provenance_values = tuple(round_row[3:9])
                provenance: PairingProvenance | None
                if all(value is None for value in provenance_values):
                    provenance = None
                else:
                    (
                        ruleset_identifier,
                        ruleset_version,
                        strategy_identifier,
                        strategy_version,
                        seed_value,
                        input_snapshot,
                    ) = provenance_values
                    if (
                        ruleset_identifier is None
                        or ruleset_version is None
                        or strategy_identifier is None
                        or strategy_version is None
                        or input_snapshot is None
                    ):
                        raise ValueError(f"round {key} has incomplete pairing provenance")
                    provenance = PairingProvenance(
                        ruleset=RulesetRef(
                            str(ruleset_identifier),
                            str(ruleset_version),
                        ),
                        strategy_identifier=str(strategy_identifier),
                        strategy_version=str(strategy_version),
                        input_snapshot=str(input_snapshot),
                        seed=(
                            None
                            if seed_value is None
                            else _require_integer(seed_value, "pairing seed")
                        ),
                    )
                pairing_provenance_by_round[key] = provenance

            for participant_row in participant_rows:
                key = (
                    str(participant_row[0]),
                    _require_integer(participant_row[1], "participant round_number"),
                )
                if key not in round_started:
                    raise ValueError(f"participant references unknown round {key}")
                participants_by_round[key].append(PlayerId(UUID(str(participant_row[2]))))

            board_specs: dict[
                tuple[str, int],
                list[tuple[int, tuple[PlayerId, PlayerId], PlayerId | None]],
            ] = {}
            board_keys: set[tuple[str, int, int]] = set()
            for board_row in board_rows:
                key = (
                    str(board_row[0]),
                    _require_integer(board_row[1], "board round_number"),
                )
                if key not in round_started:
                    raise ValueError(f"board references unknown round {key}")
                board_number = _require_integer(board_row[2], "board_number")
                board_key = (key[0], key[1], board_number)
                if board_key in board_keys:
                    raise ValueError(f"duplicate board {board_key}")
                board_keys.add(board_key)
                players: tuple[PlayerId, PlayerId] = (
                    PlayerId(UUID(str(board_row[3]))),
                    PlayerId(UUID(str(board_row[4]))),
                )
                first_player_id = (
                    None if board_row[5] is None else PlayerId(UUID(str(board_row[5])))
                )
                board_specs.setdefault(key, []).append((board_number, players, first_player_id))

            outcomes_by_board: dict[tuple[str, int, int], BoardOutcome] = {}
            for outcome_row in board_outcome_rows:
                outcome_key = (
                    str(outcome_row[0]),
                    _require_integer(outcome_row[1], "outcome round_number"),
                    _require_integer(outcome_row[2], "outcome board_number"),
                )
                if outcome_key in outcomes_by_board:
                    raise ValueError(f"duplicate outcome for board {outcome_key}")
                if outcome_key not in board_keys:
                    raise ValueError(f"board outcome references unknown board {outcome_key}")
                outcome_type = str(outcome_row[3])
                board_outcome: BoardOutcome
                if outcome_type == "game":
                    if (
                        outcome_row[4] is None
                        or outcome_row[5] is None
                        or outcome_row[6] is not None
                        or outcome_row[7] is not None
                        or outcome_row[8] is not None
                    ):
                        raise ValueError(f"game outcome for board {outcome_key} has invalid fields")
                    board_outcome = GameOutcome(
                        _require_integer(outcome_row[4], "score_1"),
                        _require_integer(outcome_row[5], "score_2"),
                    )
                elif outcome_type == "bye_forfeit":
                    if (
                        outcome_row[4] is not None
                        or outcome_row[5] is not None
                        or outcome_row[6] is None
                        or outcome_row[7] is None
                        or outcome_row[8] is None
                    ):
                        raise ValueError(
                            f"bye/forfeit outcome for board {outcome_key} has invalid fields"
                        )
                    board_outcome = ByeForfeitOutcome(
                        bye_player_id=PlayerId(UUID(str(outcome_row[6]))),
                        bye_spread=_require_integer(outcome_row[7], "bye_spread"),
                        forfeit_spread=_require_integer(
                            outcome_row[8],
                            "forfeit_spread",
                        ),
                    )
                else:
                    raise ValueError(
                        f"board outcome {outcome_key} has unknown type {outcome_type!r}"
                    )
                outcomes_by_board[outcome_key] = board_outcome

            standalone_by_round: dict[tuple[str, int], list[StandaloneOutcome]] = {
                key: [] for key in round_started
            }
            for standalone_row in standalone_rows:
                key = (
                    str(standalone_row[0]),
                    _require_integer(
                        standalone_row[1],
                        "standalone outcome round_number",
                    ),
                )
                if key not in round_started:
                    raise ValueError(f"standalone outcome references unknown round {key}")
                standalone_by_round[key].append(
                    StandaloneOutcome(
                        player_id=PlayerId(UUID(str(standalone_row[2]))),
                        kind=StandaloneOutcomeKind(str(standalone_row[3])),
                        spread=_require_integer(standalone_row[4], "spread"),
                    )
                )

            rounds_by_division: dict[str, list[Round]] = {}
            consumed_outcome_keys: set[tuple[str, int, int]] = set()
            for key, started in round_started.items():
                division_key, round_number = key
                participant_ids = participants_by_round[key]
                if not started and participant_ids:
                    raise ValueError(f"draft round {key} contains participants")
                boards: list[Board] = []
                for board_number, players, first_player_id in board_specs.get(key, ()):
                    board_key = (division_key, round_number, board_number)
                    loaded_outcome: BoardOutcome | None = outcomes_by_board.get(board_key)
                    if loaded_outcome is not None:
                        consumed_outcome_keys.add(board_key)
                    boards.append(
                        Board(
                            number=board_number,
                            players=players,
                            first_player_id=first_player_id,
                            outcome=loaded_outcome,
                        )
                    )
                round_ = Round(
                    number=round_number,
                    boards=tuple(boards),
                    standalone_outcomes=tuple(standalone_by_round[key]),
                    participants=tuple(participant_ids) if started else None,
                    pairing_provenance=pairing_provenance_by_round[key],
                )
                rounds_by_division.setdefault(division_key, []).append(round_)
            if consumed_outcome_keys != set(outcomes_by_board):
                raise ValueError("a board outcome references a missing board")

            divisions = tuple(
                Division(
                    id=DivisionId(UUID(str(division_row[0]))),
                    name=str(division_row[1]),
                    players=tuple(players_by_division.get(str(division_row[0]), ())),
                    rounds=tuple(rounds_by_division.get(str(division_row[0]), ())),
                )
                for division_row in division_rows
            )

            plan_values = (row[9], row[10], row[11])
            player_ids_by_key: dict[str, PlayerId] = {}
            division_ids_by_key: dict[str, DivisionId] = {}
            for plan_row in plan_player_rows:
                if str(plan_row[0]) != tournament_key:
                    raise ValueError(
                        f"prepared plan player mapping references unknown tournament {plan_row[0]}"
                    )
                player_ids_by_key[str(plan_row[1])] = PlayerId(UUID(str(plan_row[2])))
            for plan_row in plan_division_rows:
                if str(plan_row[0]) != tournament_key:
                    raise ValueError(
                        f"prepared plan division mapping references unknown tournament "
                        f"{plan_row[0]}"
                    )
                division_ids_by_key[str(plan_row[1])] = DivisionId(UUID(str(plan_row[2])))

            prepared_plan: PreparedPlan | None
            if all(value is None for value in plan_values):
                if player_ids_by_key or division_ids_by_key:
                    raise ValueError("prepared plan mapping rows exist without a prepared plan")
                prepared_plan = None
            else:
                plan_version_raw, plan_json_raw, plan_digest_raw = plan_values
                if plan_version_raw is None or plan_json_raw is None or plan_digest_raw is None:
                    raise ValueError("incomplete prepared plan columns")
                if not player_ids_by_key:
                    raise ValueError("prepared plan has no player key mappings")
                prepared_plan = PreparedPlan(
                    plan_version=_require_integer(
                        plan_version_raw,
                        "prepared_plan_version",
                    ),
                    canonical_json=str(plan_json_raw),
                    digest=str(plan_digest_raw),
                    player_ids_by_key=player_ids_by_key,
                    division_ids_by_key=division_ids_by_key,
                )

            policies_by_division: dict[str, list[RoundPairingPolicy]] = {}
            for schedule_row in schedule_rows:
                division_key = str(schedule_row[0])
                if division_key not in division_ids:
                    raise ValueError(f"pairing schedule references unknown division {division_key}")
                options_json, as_of_round = decode_schedule_policy_options(
                    str(schedule_row[4]),
                    "pairing schedule options_json",
                )
                policies_by_division.setdefault(division_key, []).append(
                    RoundPairingPolicy(
                        round_number=_require_integer(
                            schedule_row[1],
                            "pairing schedule round_number",
                        ),
                        strategy_identifier=str(schedule_row[2]),
                        strategy_version=str(schedule_row[3]),
                        options_json=options_json,
                        as_of_round=as_of_round,
                    )
                )
            pairing_schedule = tuple(
                DivisionPairingSchedule(
                    division_id=DivisionId(UUID(division_key)),
                    rounds=tuple(policies),
                )
                for division_key, policies in sorted(policies_by_division.items())
            )

            return Tournament(
                id=TournamentId(UUID(str(row[0]))),
                name=str(row[1]),
                ruleset=RulesetRef(str(row[2]), str(row[3])),
                planned_rounds=int(row[4]),
                status=TournamentStatus(str(row[5])),
                state_version=int(row[6]),
                default_bye_spread=_require_integer(row[7], "default_bye_spread"),
                default_forfeit_spread=_require_integer(
                    row[8],
                    "default_forfeit_spread",
                ),
                divisions=divisions,
                prepared_plan=prepared_plan,
                pairing_schedule=pairing_schedule,
            )
        except (DomainError, KeyError, TypeError, ValueError) as exc:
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
