import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    AuditEntry,
    ChangeSource,
    RequestContext,
    StaleStateError,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    TournamentService,
)
from dornkirk.domain import (
    Division,
    DivisionId,
    Player,
    PlayerDetails,
    PlayerId,
    RulesetRef,
    Tournament,
    TournamentId,
    TournamentStatus,
)
from dornkirk.storage import (
    InvalidTournamentFileError,
    SqliteTournamentRepository,
    TournamentFileExistsError,
    TournamentFileNotFoundError,
    TournamentStorageError,
    UnsupportedSchemaError,
)

NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
ASSISTANT = RequestContext(Actor("assistant", "Dornkirk Assistant"), ChangeSource.ASSISTANT)
AUTOMATED = RequestContext(Actor("simulator", "Tournament Simulator"), ChangeSource.AUTOMATED)
RULESET = RulesetRef("wespa", "2026.1")


class FixedClock:
    def now(self) -> datetime:
        return NOW


class SequentialIdGenerator:
    def __init__(self) -> None:
        self._tournament_value = 1000
        self._division_value = 2000
        self._player_value = 3000

    def new_tournament_id(self) -> TournamentId:
        self._tournament_value += 1
        return TournamentId(UUID(int=self._tournament_value))

    def new_division_id(self) -> DivisionId:
        self._division_value += 1
        return DivisionId(UUID(int=self._division_value))

    def new_player_id(self) -> PlayerId:
        self._player_value += 1
        return PlayerId(UUID(int=self._player_value))


def _service(repository: SqliteTournamentRepository) -> TournamentService:
    return TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )


def _division_named(tournament: Tournament, name: str) -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"Division {name!r} was not found in test tournament.")


def _player_named(tournament: Tournament, name: str) -> Player:
    for division in tournament.divisions:
        for player in division.players:
            if player.details.name == name:
                return player
    raise AssertionError(f"Player {name!r} was not found in test tournament.")


def _audit_entry(version: int, operation: str = "test.operation") -> AuditEntry:
    return AuditEntry(
        version=version,
        timestamp=NOW,
        operation=operation,
        actor=HUMAN.actor,
        source=HUMAN.source,
    )


def _new_tournament() -> Tournament:
    return Tournament.create(
        id=TournamentId(UUID(int=1)),
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=8,
    )


def _build_event(service: TournamentService) -> Tournament:
    tournament = service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=8,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    tournament = service.add_division("Intermediate", context=HUMAN)
    tournament = service.add_division("Novice", context=HUMAN)
    open_id = _division_named(tournament, "Open").id
    intermediate_id = _division_named(tournament, "Intermediate").id
    novice_id = _division_named(tournament, "Novice").id

    tournament = service.add_player(
        open_id,
        PlayerDetails("Alice", "W1", 1800, "USA"),
        display_number=1,
        context=HUMAN,
    )
    tournament = service.add_player(
        open_id,
        PlayerDetails("Bob", "W2", 1700),
        display_number=3,
        context=HUMAN,
    )
    tournament = service.add_player(
        intermediate_id,
        PlayerDetails("Cara"),
        display_number=1,
        context=HUMAN,
    )
    tournament = service.add_player(
        novice_id,
        PlayerDetails("Dana", None, None, "CAN"),
        display_number=1,
        context=HUMAN,
    )
    tournament = service.add_player(
        open_id,
        PlayerDetails("Eve", rating=1500),
        context=ASSISTANT,
    )
    bob_id = _player_named(tournament, "Bob").id
    tournament = service.update_player(
        bob_id,
        PlayerDetails("Bob", "W2", 1750, "GBR"),
        context=AUTOMATED,
    )
    dana_id = _player_named(tournament, "Dana").id
    tournament = service.move_player(
        dana_id,
        intermediate_id,
        display_number=2,
        context=ASSISTANT,
    )
    tournament = service.remove_division(novice_id, context=HUMAN)
    tournament = service.reorder_divisions((intermediate_id, open_id), context=HUMAN)
    tournament = service.reconfigure_tournament(
        name="Spring Finals",
        ruleset=RulesetRef("wespa", "2027.1"),
        planned_rounds=10,
        context=ASSISTANT,
    )
    tournament = service.start_tournament(context=AUTOMATED)
    return service.complete_tournament(context=HUMAN)


def _create_event_file(
    tmp_path: Path, filename: str = "spring.db"
) -> tuple[Path, Tournament, tuple[AuditEntry, ...]]:
    path = tmp_path / filename
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament = _build_event(service)
    history = service.audit_history()
    repository.close()
    return path, tournament, history


def test_complete_state_audit_and_file_round_trip(tmp_path: Path) -> None:
    path, expected, history = _create_event_file(tmp_path)

    assert expected.status is TournamentStatus.COMPLETED
    assert [division.name for division in expected.divisions] == [
        "Intermediate",
        "Open",
    ]
    assert [player.display_number for player in expected.divisions[0].players] == [1, 2]
    assert [player.display_number for player in expected.divisions[1].players] == [1, 2, 3]
    assert _player_named(expected, "Alice").details == PlayerDetails("Alice", "W1", 1800, "USA")
    assert _player_named(expected, "Cara").details.rating is None
    assert _player_named(expected, "Cara").details.country is None
    assert path.exists()
    assert sorted(item.name for item in tmp_path.iterdir()) == ["spring.db"]

    with SqliteTournamentRepository.open(path) as reopened:
        service = _service(reopened)
        assert service.get_tournament() == expected
        assert service.audit_history() == history

    reorder_entry = next(entry for entry in history if entry.operation == "division.reorder")
    assert isinstance(reorder_entry.details_dict()["division_ids"], tuple)
    assert {entry.source for entry in history} == {
        ChangeSource.HUMAN,
        ChangeSource.ASSISTANT,
        ChangeSource.AUTOMATED,
    }


def test_copied_database_reopens_with_the_complete_record(tmp_path: Path) -> None:
    path, expected, history = _create_event_file(tmp_path)
    copy_path = tmp_path / "copied-tournament.db"
    shutil.copyfile(path, copy_path)

    assert copy_path.read_bytes() == path.read_bytes()
    with SqliteTournamentRepository.open(copy_path) as repository:
        service = _service(repository)
        assert service.get_tournament() == expected
        assert service.audit_history() == history


def test_new_empty_file_raises_tournament_not_found_until_created(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    repository = SqliteTournamentRepository.create_file(path)
    try:
        service = _service(repository)
        with pytest.raises(TournamentNotFoundError):
            service.get_tournament()
        with pytest.raises(TournamentNotFoundError):
            service.audit_history()
        with pytest.raises(TournamentNotFoundError):
            service.start_tournament(context=HUMAN)
        assert repository.path == path
    finally:
        repository.close()


def test_create_file_contains_the_initial_schema(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    repository = SqliteTournamentRepository.create_file(path)
    repository.close()
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        tables = {str(row[0]) for row in rows}
        versions = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
    finally:
        connection.close()

    assert {"schema_migrations", "tournament", "divisions", "players", "audit_entries"} <= tables
    assert [row[0] for row in versions] == [1]


def test_duplicate_creation_is_rejected_without_changing_the_file(tmp_path: Path) -> None:
    path = tmp_path / "spring.db"
    repository = SqliteTournamentRepository.create_file(path)
    try:
        service = _service(repository)
        first = service.create_tournament(
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            context=HUMAN,
        )
        history = service.audit_history()
        with pytest.raises(TournamentAlreadyExistsError):
            service.create_tournament(
                name="Another Open",
                ruleset=RULESET,
                planned_rounds=8,
                context=ASSISTANT,
            )
        assert service.get_tournament() == first
        assert service.audit_history() == history
    finally:
        repository.close()


def test_stale_save_is_rejected_without_writing(tmp_path: Path) -> None:
    path = tmp_path / "stale.db"
    repository = SqliteTournamentRepository.create_file(path)
    try:
        service = _service(repository)
        first = service.create_tournament(
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            context=HUMAN,
        )
        second = first.reconfigure(name="Autumn Open")
        repository.save(second, expected_version=1, audit_entry=_audit_entry(2))
        third = second.reconfigure(name="Winter Open")

        with pytest.raises(StaleStateError) as exc_info:
            repository.save(third, expected_version=1, audit_entry=_audit_entry(3))

        assert exc_info.value.expected_version == 1
        assert exc_info.value.actual_version == 2
        assert repository.get() == second
        assert [entry.version for entry in repository.audit_history()] == [1, 2]
    finally:
        repository.close()

    with SqliteTournamentRepository.open(path) as reopened:
        assert reopened.get() == second
        assert [entry.version for entry in reopened.audit_history()] == [1, 2]


def test_audit_history_detects_missing_entries(tmp_path: Path) -> None:
    path, _, _ = _create_event_file(tmp_path)
    connection = sqlite3.connect(path)
    try:
        connection.execute("DELETE FROM audit_entries WHERE version = 3")
        connection.commit()
    finally:
        connection.close()

    with (
        SqliteTournamentRepository.open(path) as repository,
        pytest.raises(InvalidTournamentFileError, match="does not match"),
    ):
        repository.audit_history()


def test_failed_write_rolls_back_tournament_change_and_audit(tmp_path: Path) -> None:
    path = tmp_path / "rollback.db"
    repository = SqliteTournamentRepository.create_file(path)
    try:
        service = _service(repository)
        first = service.create_tournament(
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            context=HUMAN,
        )
        trigger_connection = sqlite3.connect(path, isolation_level=None)
        try:
            trigger_connection.execute(
                """
                CREATE TRIGGER fail_second_audit
                BEFORE INSERT ON audit_entries
                WHEN NEW.version = 2
                BEGIN
                    SELECT RAISE(ABORT, 'forced audit failure');
                END
                """
            )
        finally:
            trigger_connection.close()

        with pytest.raises(TournamentStorageError, match="Could not save"):
            service.add_division("Open", context=HUMAN)

        assert service.get_tournament() == first
        assert [entry.version for entry in service.audit_history()] == [1]

        trigger_connection = sqlite3.connect(path, isolation_level=None)
        try:
            trigger_connection.execute("DROP TRIGGER fail_second_audit")
        finally:
            trigger_connection.close()

        updated = service.add_division("Open", context=HUMAN)
        assert updated.state_version == 2
        assert [entry.version for entry in service.audit_history()] == [1, 2]
    finally:
        repository.close()


def test_create_refuses_to_overwrite_and_requires_parent_directory(tmp_path: Path) -> None:
    existing = tmp_path / "existing.db"
    existing.write_bytes(b"keep this content")

    with pytest.raises(TournamentFileExistsError):
        SqliteTournamentRepository.create_file(existing)

    assert existing.read_bytes() == b"keep this content"

    missing_parent = tmp_path / "missing" / "event.db"
    with pytest.raises(TournamentStorageError, match="Parent directory"):
        SqliteTournamentRepository.create_file(missing_parent)
    assert not missing_parent.exists()


def test_open_rejects_missing_files_directories_and_non_databases(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    with pytest.raises(TournamentFileNotFoundError):
        SqliteTournamentRepository.open(missing)
    with pytest.raises(TournamentStorageError, match="not a file"):
        SqliteTournamentRepository.open(tmp_path)

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is not a sqlite database")
    with pytest.raises(InvalidTournamentFileError):
        SqliteTournamentRepository.open(corrupt)

    foreign = tmp_path / "foreign.db"
    connection = sqlite3.connect(foreign)
    try:
        connection.execute("CREATE TABLE notes (body TEXT NOT NULL)")
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(InvalidTournamentFileError, match="not a Dornkirk"):
        SqliteTournamentRepository.open(foreign)


def test_open_rejects_a_newer_schema(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    SqliteTournamentRepository.create_file(path).close()
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            INSERT INTO schema_migrations (version, name, applied_at)
            VALUES (999, 'future schema', '2026-01-15T09:30:00+00:00')
            """
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(UnsupportedSchemaError) as exc_info:
        SqliteTournamentRepository.open(path)

    assert exc_info.value.found_version == 999
    assert exc_info.value.supported_version == 1


def test_database_constraints_protect_names_numbers_and_relationships(
    tmp_path: Path,
) -> None:
    path = tmp_path / "constraints.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament = service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=8,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    open_id = tournament.divisions[0].id
    service.add_player(
        open_id,
        PlayerDetails("Alice"),
        display_number=1,
        context=HUMAN,
    )
    repository.close()

    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO divisions (id, tournament_id, name, display_order)
                VALUES (?, ?, 'open', 1)
                """,
                (str(UUID(int=9001)), str(tournament.id)),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO players (
                    id, division_id, display_number, name
                ) VALUES (?, ?, 1, 'Duplicate Number')
                """,
                (str(UUID(int=9002)), str(open_id)),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO players (
                    id, division_id, display_number, name
                ) VALUES (?, ?, 2, 'Missing Division')
                """,
                (str(UUID(int=9003)), str(UUID(int=9004))),
            )
    finally:
        connection.close()
