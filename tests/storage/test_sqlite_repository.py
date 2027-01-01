import shutil
import sqlite3
from dataclasses import replace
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
    Board,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    GameOutcome,
    PairingProvenance,
    Player,
    PlayerDetails,
    PlayerId,
    PlayerStatus,
    Round,
    RoundStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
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
from dornkirk.storage.migrations import MIGRATIONS, apply_migrations
from tests.support import confirmed_player

NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
ASSISTANT = RequestContext(Actor("assistant", "Dornkirk Assistant"), ChangeSource.ASSISTANT)
AUTOMATED = RequestContext(Actor("simulator", "Tournament Simulator"), ChangeSource.AUTOMATED)
RULESET = RulesetRef("wespa", "2026.1")
PROVENANCE = PairingProvenance(
    ruleset=RULESET,
    strategy_identifier="seeded_random",
    strategy_version="1",
    input_snapshot='{"round_number":1,"seed":42}',
    seed=42,
)
REPLACEMENT_PROVENANCE = PairingProvenance(
    ruleset=RulesetRef("wespa", "2027.1"),
    strategy_identifier="round_robin",
    strategy_version="2",
    input_snapshot='{"options":{"kind":"round_robin"},"round_number":1}',
    seed=None,
)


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


def _provenance_tournament(provenance: PairingProvenance | None = PROVENANCE) -> Tournament:
    tournament_id = TournamentId(UUID(int=701))
    division_id = DivisionId(UUID(int=702))
    player_ids = tuple(PlayerId(UUID(int=number)) for number in range(711, 715))
    players = tuple(
        Player(
            id=player_id,
            display_number=number,
            details=confirmed_player(f"Player {number}"),
        )
        for number, player_id in enumerate(player_ids, start=1)
    )
    round_ = Round(
        number=1,
        boards=(
            Board(1, (player_ids[0], player_ids[1])),
            Board(2, (player_ids[2], player_ids[3])),
        ),
        participants=player_ids,
        pairing_provenance=provenance,
    )
    return Tournament(
        id=tournament_id,
        name="Provenance Open",
        ruleset=RULESET,
        planned_rounds=2,
        status=TournamentStatus.IN_PROGRESS,
        state_version=1,
        divisions=(
            Division(
                id=division_id,
                name="Open",
                players=players,
                rounds=(round_,),
            ),
        ),
    )


def _with_round_provenance(
    tournament: Tournament,
    provenance: PairingProvenance | None,
    *,
    state_version: int,
) -> Tournament:
    division = tournament.divisions[0]
    round_ = replace(division.rounds[0], pairing_provenance=provenance)
    updated_division = replace(division, rounds=(round_,))
    return replace(
        tournament,
        state_version=state_version,
        divisions=(updated_division,),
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
        confirmed_player("Alice", "W1", 1800, "USA"),
        display_number=1,
        context=HUMAN,
    )
    tournament = service.add_player(
        open_id,
        confirmed_player("Bob", "W2", 1700),
        display_number=3,
        context=HUMAN,
    )
    tournament = service.add_player(
        intermediate_id,
        confirmed_player("Cara"),
        display_number=1,
        context=HUMAN,
    )
    tournament = service.add_player(
        novice_id,
        confirmed_player("Dana", None, None, "CAN"),
        display_number=1,
        context=HUMAN,
    )
    tournament = service.add_player(
        open_id,
        confirmed_player("Eve", rating=1500),
        context=ASSISTANT,
    )
    bob_id = _player_named(tournament, "Bob").id
    tournament = service.update_player(
        bob_id,
        confirmed_player("Bob", "W2", 1750, "GBR"),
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
    return service.start_tournament(context=AUTOMATED)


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


def _started_single_division(
    service: TournamentService,
    *,
    players: tuple[str, ...] = ("Alice", "Bob", "Cara", "Dan"),
    planned_rounds: int = 2,
    default_bye_spread: int = 100,
    default_forfeit_spread: int = -100,
    division_name: str = "Open",
) -> tuple[Tournament, DivisionId]:
    tournament = service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
        default_bye_spread=default_bye_spread,
        default_forfeit_spread=default_forfeit_spread,
        context=HUMAN,
    )
    tournament = service.add_division(division_name, context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in players:
        tournament = service.add_player(
            division_id,
            confirmed_player(name),
            context=HUMAN,
        )
    return service.start_tournament(context=HUMAN), division_id


def _round(tournament: Tournament, number: int, division_index: int = 0) -> Round:
    return tournament.divisions[division_index].rounds[number - 1]


def _board(tournament: Tournament, round_number: int, board_number: int) -> Board:
    return next(
        board for board in _round(tournament, round_number).boards if board.number == board_number
    )


def _reopen_equals(
    path: Path,
    expected: Tournament,
    history: tuple[AuditEntry, ...],
) -> None:
    with SqliteTournamentRepository.open(path) as repository:
        service = _service(repository)
        assert service.get_tournament() == expected
        assert service.audit_history() == history


def _copy_and_reopen_equals(
    source: Path,
    destination: Path,
    expected: Tournament,
    history: tuple[AuditEntry, ...],
) -> None:
    shutil.copyfile(source, destination)
    assert destination.read_bytes() == source.read_bytes()
    _reopen_equals(destination, expected, history)


def test_complete_state_audit_and_file_round_trip(tmp_path: Path) -> None:
    path, expected, history = _create_event_file(tmp_path)

    assert expected.status is TournamentStatus.IN_PROGRESS
    assert [division.name for division in expected.divisions] == [
        "Intermediate",
        "Open",
    ]
    assert [player.display_number for player in expected.divisions[0].players] == [1, 2]
    assert [player.display_number for player in expected.divisions[1].players] == [1, 2, 3]
    assert _player_named(expected, "Alice").details == confirmed_player("Alice", "W1", 1800, "USA")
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

    assert {
        "schema_migrations",
        "tournament",
        "divisions",
        "players",
        "audit_entries",
        "rounds",
        "round_participants",
        "boards",
        "board_outcomes",
        "standalone_outcomes",
        "prepared_plan_players",
        "prepared_plan_divisions",
        "pairing_schedule",
    } <= tables
    assert [row[0] for row in versions] == [1, 2, 3, 4, 5, 6]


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
            VALUES (7, 'future schema', '2026-01-15T09:30:00+00:00')
            """
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(UnsupportedSchemaError) as exc_info:
        SqliteTournamentRepository.open(path)

    assert exc_info.value.found_version == 7
    assert exc_info.value.supported_version == 6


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
        confirmed_player("Alice"),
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


def _write_legacy_v1_database(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;

            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY CHECK (version > 0),
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );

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
            );

            CREATE TABLE divisions (
                id TEXT PRIMARY KEY,
                tournament_id TEXT NOT NULL
                    REFERENCES tournament(id) ON DELETE CASCADE,
                name TEXT NOT NULL CHECK (length(trim(name)) > 0),
                display_order INTEGER NOT NULL CHECK (display_order >= 0)
            );

            CREATE UNIQUE INDEX divisions_tournament_name_nocase
                ON divisions (tournament_id, name COLLATE NOCASE);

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
            );

            CREATE UNIQUE INDEX players_wespa_id_unique
                ON players (wespa_id) WHERE wespa_id IS NOT NULL;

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
            );
            """
        )
        tournament_id = TournamentId(UUID(int=101))
        open_id = DivisionId(UUID(int=201))
        intermediate_id = DivisionId(UUID(int=202))
        alice_id = PlayerId(UUID(int=301))
        bob_id = PlayerId(UUID(int=302))
        cara_id = PlayerId(UUID(int=303))
        connection.execute(
            """
            INSERT INTO schema_migrations (version, name, applied_at)
            VALUES (1, 'initial tournament schema', '2026-01-10T08:00:00+00:00')
            """
        )
        connection.execute(
            """
            INSERT INTO tournament (
                singleton, id, name, ruleset_identifier, ruleset_version,
                planned_rounds, status, state_version
            ) VALUES (1, ?, 'Legacy Open', 'wespa', '2025.1', 2, 'in_progress', 3)
            """,
            (str(tournament_id),),
        )
        connection.execute(
            """
            INSERT INTO divisions (id, tournament_id, name, display_order)
            VALUES (?, ?, 'Open', 0), (?, ?, 'Intermediate', 1)
            """,
            (
                str(open_id),
                str(tournament_id),
                str(intermediate_id),
                str(tournament_id),
            ),
        )
        connection.execute(
            """
            INSERT INTO players (
                id, division_id, display_number, name, wespa_id, rating, country
            ) VALUES
                (?, ?, 1, 'Alice Legacy', 'W-LEGACY-1', 1800, 'USA'),
                (?, ?, 2, 'Bob Legacy', NULL, NULL, NULL),
                (?, ?, 4, 'Cara Legacy', 'W-LEGACY-3', 1550, 'CAN')
            """,
            (
                str(alice_id),
                str(open_id),
                str(bob_id),
                str(open_id),
                str(cara_id),
                str(intermediate_id),
            ),
        )
        audit_rows = (
            (
                1,
                "2026-01-10T08:00:00+00:00",
                "tournament.create",
                "legacy-director",
                "Legacy Director",
                "human",
                '{"name":"Legacy Open","ruleset_identifier":"wespa",'
                '"ruleset_version":"2025.1","planned_rounds":2}',
            ),
            (
                2,
                "2026-01-10T08:05:00+00:00",
                "division.add",
                "importer",
                "Import Bot",
                "automated",
                '{"division_id":"' + str(open_id) + '","name":"Open"}',
            ),
            (
                3,
                "2026-01-10T08:10:00+00:00",
                "player.add",
                "setup-assistant",
                "Setup Assistant",
                "assistant",
                '{"player_id":"' + str(alice_id) + '","name":"Alice Legacy"}',
            ),
        )
        connection.executemany(
            """
            INSERT INTO audit_entries (
                version, timestamp, operation, actor_identifier,
                actor_display_name, source, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            audit_rows,
        )
        connection.commit()
    finally:
        connection.close()


def test_schema_v1_file_migrates_without_loss_and_supports_rounds(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-v1.db"
    _write_legacy_v1_database(path)

    legacy_tournament_id = TournamentId(UUID(int=101))
    open_id = DivisionId(UUID(int=201))
    intermediate_id = DivisionId(UUID(int=202))
    alice_id = PlayerId(UUID(int=301))
    bob_id = PlayerId(UUID(int=302))
    cara_id = PlayerId(UUID(int=303))
    expected = Tournament(
        id=legacy_tournament_id,
        name="Legacy Open",
        ruleset=RulesetRef("wespa", "2025.1"),
        planned_rounds=2,
        status=TournamentStatus.IN_PROGRESS,
        state_version=3,
        default_bye_spread=100,
        default_forfeit_spread=-100,
        divisions=(
            Division(
                id=open_id,
                name="Open",
                players=(
                    Player(
                        id=alice_id,
                        display_number=1,
                        details=PlayerDetails("Alice Legacy", "W-LEGACY-1", 1800, "USA"),
                    ),
                    Player(
                        id=bob_id,
                        display_number=2,
                        details=PlayerDetails("Bob Legacy"),
                    ),
                ),
            ),
            Division(
                id=intermediate_id,
                name="Intermediate",
                players=(
                    Player(
                        id=cara_id,
                        display_number=4,
                        details=PlayerDetails("Cara Legacy", "W-LEGACY-3", 1550, "CAN"),
                    ),
                ),
            ),
        ),
    )
    expected_history = (
        AuditEntry(
            version=1,
            timestamp=datetime(2026, 1, 10, 8, 0, tzinfo=UTC),
            operation="tournament.create",
            actor=Actor("legacy-director", "Legacy Director"),
            source=ChangeSource.HUMAN,
            details=(
                ("name", "Legacy Open"),
                ("ruleset_identifier", "wespa"),
                ("ruleset_version", "2025.1"),
                ("planned_rounds", 2),
            ),
        ),
        AuditEntry(
            version=2,
            timestamp=datetime(2026, 1, 10, 8, 5, tzinfo=UTC),
            operation="division.add",
            actor=Actor("importer", "Import Bot"),
            source=ChangeSource.AUTOMATED,
            details=(("division_id", str(open_id)), ("name", "Open")),
        ),
        AuditEntry(
            version=3,
            timestamp=datetime(2026, 1, 10, 8, 10, tzinfo=UTC),
            operation="player.add",
            actor=Actor("setup-assistant", "Setup Assistant"),
            source=ChangeSource.ASSISTANT,
            details=(("player_id", str(alice_id)), ("name", "Alice Legacy")),
        ),
    )

    with SqliteTournamentRepository.open(path) as repository:
        service = _service(repository)
        assert service.get_tournament() == expected
        assert service.audit_history() == expected_history

        service.create_round(open_id, context=HUMAN)
        service.set_draft_round(
            open_id,
            1,
            (Board(1, (alice_id, bob_id), first_player_id=alice_id),),
            context=HUMAN,
        )
        service.start_round(open_id, 1, context=HUMAN)
        migrated = service.record_game_result(open_id, 1, 1, 425, 390, context=HUMAN)
        history = service.audit_history()

    assert migrated.state_version == 7
    assert [round_.number for round_ in migrated.divisions[0].rounds] == [1]
    assert _round(migrated, 1).status is RoundStatus.COMPLETED
    assert _board(migrated, 1, 1).outcome == GameOutcome(425, 390)
    assert history[:3] == expected_history
    assert [entry.operation for entry in history[3:]] == [
        "round.create",
        "round.draft.replace",
        "round.start",
        "result.game.record",
    ]
    assert [entry.version for entry in history] == list(range(1, 8))

    connection = sqlite3.connect(path)
    try:
        versions = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        spreads = connection.execute(
            "SELECT default_bye_spread, default_forfeit_spread FROM tournament"
        ).fetchone()
        statuses = connection.execute("SELECT status FROM players").fetchall()
        plan_columns = connection.execute(
            """
            SELECT prepared_plan_version, prepared_plan_json, prepared_plan_digest
            FROM tournament
            """
        ).fetchone()
        schedule_rows = connection.execute(
            "SELECT division_id, round_number FROM pairing_schedule"
        ).fetchall()
    finally:
        connection.close()
    assert [row[0] for row in versions] == [1, 2, 3, 4, 5, 6]
    assert spreads == (100, -100)
    assert {row[0] for row in statuses} == {"active"}
    assert _round(migrated, 1).pairing_provenance is None
    assert migrated.prepared_plan is None
    assert migrated.pairing_schedule == ()
    assert plan_columns == (None, None, None)
    assert schedule_rows == []

    _reopen_equals(path, migrated, history)


def test_draft_round_plans_round_trip_including_empty_round_and_copy(
    tmp_path: Path,
) -> None:
    path = tmp_path / "draft.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(
        service,
        players=("P1", "P2", "P3", "P4", "P5", "P6"),
        planned_rounds=2,
    )
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    p4 = _player_named(tournament, "P4").id
    p5 = _player_named(tournament, "P5").id
    p6 = _player_named(tournament, "P6").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(3, (p5, p6), first_player_id=p6),
            Board(1, (p1, p2), first_player_id=p1),
        ),
        (
            StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 125),
            StandaloneOutcome(p4, StandaloneOutcomeKind.FORFEIT, -50),
        ),
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)
    expected = service.get_tournament()
    history = service.audit_history()
    repository.close()

    round_one = _round(expected, 1)
    round_two = _round(expected, 2)
    assert round_one.status is RoundStatus.DRAFT
    assert round_one.participants is None
    assert [board.number for board in round_one.boards] == [1, 3]
    assert _board(expected, 1, 1) == Board(1, (p1, p2), first_player_id=p1)
    assert _board(expected, 1, 3) == Board(3, (p5, p6), first_player_id=p6)
    assert round_one.standalone_outcomes == tuple(
        sorted(
            (
                StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 125),
                StandaloneOutcome(p4, StandaloneOutcomeKind.FORFEIT, -50),
            ),
            key=lambda outcome: str(outcome.player_id),
        )
    )
    assert round_two.boards == ()
    assert round_two.standalone_outcomes == ()
    assert round_two.participants is None
    assert round_two.status is RoundStatus.DRAFT

    _reopen_equals(path, expected, history)
    _copy_and_reopen_equals(path, tmp_path / "draft-copied.db", expected, history)


def test_started_round_with_participants_and_unresolved_boards_round_trips(
    tmp_path: Path,
) -> None:
    path = tmp_path / "started-unresolved.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p2),
            Board(2, (p3, p4)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    expected = service.get_tournament()
    history = service.audit_history()
    repository.close()

    round_one = _round(expected, 1)
    assert round_one.status is RoundStatus.IN_PROGRESS
    assert round_one.participants == tuple(sorted((p1, p2, p3, p4), key=str))
    assert all(board.outcome is None for board in round_one.boards)
    assert _board(expected, 1, 1) == Board(1, (p1, p2), first_player_id=p2)

    _reopen_equals(path, expected, history)
    _copy_and_reopen_equals(
        path,
        tmp_path / "started-unresolved-copied.db",
        expected,
        history,
    )


def test_started_round_with_zero_participants_is_distinct_from_draft(
    tmp_path: Path,
) -> None:
    path = tmp_path / "zero-participants.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(
        service,
        players=("Alice", "Bob"),
        planned_rounds=2,
    )
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id

    service.withdraw_player(p1, context=HUMAN)
    service.withdraw_player(p2, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    service.start_round(division_id, 1, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    expected = service.get_tournament()
    history = service.audit_history()
    repository.close()

    started_empty = _round(expected, 1)
    draft_empty = _round(expected, 2)
    assert started_empty.participants == ()
    assert started_empty.participants is not None
    assert started_empty.status is RoundStatus.COMPLETED
    assert draft_empty.participants is None
    assert draft_empty.status is RoundStatus.DRAFT

    _reopen_equals(path, expected, history)
    _copy_and_reopen_equals(
        path,
        tmp_path / "zero-participants-copied.db",
        expected,
        history,
    )


def test_game_outcomes_negative_draws_and_board_order_round_trip(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game-outcomes.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(
        service,
        players=("P1", "P2", "P3", "P4", "P5", "P6"),
        planned_rounds=1,
    )
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    p4 = _player_named(tournament, "P4").id
    p5 = _player_named(tournament, "P5").id
    p6 = _player_named(tournament, "P6").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(4, (p5, p6), first_player_id=p6),
            Board(2, (p1, p2)),
            Board(1, (p3, p4), first_player_id=p3),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 350, 350, context=HUMAN)
    service.record_game_result(division_id, 1, 4, -50, -100, context=HUMAN)
    expected = service.get_tournament()
    history = service.audit_history()
    repository.close()

    round_one = _round(expected, 1)
    assert round_one.status is RoundStatus.COMPLETED
    assert [board.number for board in round_one.boards] == [1, 2, 4]
    assert _board(expected, 1, 1).outcome == GameOutcome(400, 350)
    assert _board(expected, 1, 2).outcome == GameOutcome(350, 350)
    assert _board(expected, 1, 4).outcome == GameOutcome(-50, -100)
    assert _board(expected, 1, 4).first_player_id == p6

    _reopen_equals(path, expected, history)
    _copy_and_reopen_equals(
        path,
        tmp_path / "game-outcomes-copied.db",
        expected,
        history,
    )


def test_board_bye_forfeits_and_signed_standalone_outcomes_round_trip(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bye-forfeit.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(service, planned_rounds=2)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_no_show(division_id, 1, 1, p2, context=HUMAN)
    service.record_no_show(
        division_id,
        1,
        2,
        p3,
        bye_spread=40,
        forfeit_spread=-60,
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        2,
        (Board(1, (p1, p2)),),
        (
            StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 75),
            StandaloneOutcome(p4, StandaloneOutcomeKind.FORFEIT, -25),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 2, context=HUMAN)
    service.record_game_result(division_id, 2, 1, 360, 340, context=HUMAN)
    expected = service.get_tournament()
    history = service.audit_history()
    repository.close()

    round_one = _round(expected, 1)
    round_two = _round(expected, 2)
    assert round_one.status is RoundStatus.COMPLETED
    assert _board(expected, 1, 1).outcome == ByeForfeitOutcome(p1, 100, -100)
    assert _board(expected, 1, 2).outcome == ByeForfeitOutcome(p4, 40, -60)
    assert round_two.status is RoundStatus.COMPLETED
    assert round_two.standalone_outcomes == tuple(
        sorted(
            (
                StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 75),
                StandaloneOutcome(p4, StandaloneOutcomeKind.FORFEIT, -25),
            ),
            key=lambda outcome: str(outcome.player_id),
        )
    )

    _reopen_equals(path, expected, history)
    _copy_and_reopen_equals(
        path,
        tmp_path / "bye-forfeit-copied.db",
        expected,
        history,
    )


def test_custom_default_spreads_and_withdrawn_status_survive_reopen(
    tmp_path: Path,
) -> None:
    path = tmp_path / "spreads.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament = service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=1,
        context=HUMAN,
    )
    tournament = service.reconfigure_tournament(
        default_bye_spread=60,
        default_forfeit_spread=-80,
        context=ASSISTANT,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in ("P1", "P2", "P3"):
        tournament = service.add_player(division_id, confirmed_player(name), context=HUMAN)
    tournament = service.start_tournament(context=HUMAN)
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    expected = service.withdraw_player(p3, context=HUMAN)
    history = service.audit_history()
    repository.close()

    assert expected.default_bye_spread == 60
    assert expected.default_forfeit_spread == -80
    assert _player_named(expected, "P3").status is PlayerStatus.WITHDRAWN
    _reopen_equals(path, expected, history)

    with SqliteTournamentRepository.open(path) as reopened:
        reopened_service = _service(reopened)
        loaded = reopened_service.get_tournament()
        assert loaded.default_bye_spread == 60
        assert loaded.default_forfeit_spread == -80
        assert _player_named(loaded, "P3").status is PlayerStatus.WITHDRAWN

        reopened_service.create_round(division_id, context=HUMAN)
        reopened_service.set_draft_round(
            division_id,
            1,
            (Board(1, (p1, p2)),),
            context=HUMAN,
        )
        reopened_service.start_round(division_id, 1, context=HUMAN)
        final = reopened_service.record_no_show(division_id, 1, 1, p2, context=HUMAN)
        final_history = reopened_service.audit_history()

    assert _board(final, 1, 1).outcome == ByeForfeitOutcome(p1, 60, -80)
    _reopen_equals(path, final, final_history)


def test_multiple_divisions_independent_rounds_and_completed_tournament_round_trip(
    tmp_path: Path,
) -> None:
    path = tmp_path / "completed.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament = service.create_tournament(
        name="Two Division Open",
        ruleset=RULESET,
        planned_rounds=2,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    tournament = service.add_division("Intermediate", context=HUMAN)
    open_id = _division_named(tournament, "Open").id
    intermediate_id = _division_named(tournament, "Intermediate").id
    for name in ("O1", "O2", "O3", "O4"):
        tournament = service.add_player(open_id, confirmed_player(name), context=HUMAN)
    for name in ("I1", "I2"):
        tournament = service.add_player(
            intermediate_id,
            confirmed_player(name),
            context=HUMAN,
        )
    tournament = service.start_tournament(context=HUMAN)
    o1 = _player_named(tournament, "O1").id
    o2 = _player_named(tournament, "O2").id
    o3 = _player_named(tournament, "O3").id
    o4 = _player_named(tournament, "O4").id
    i1 = _player_named(tournament, "I1").id
    i2 = _player_named(tournament, "I2").id

    service.create_round(open_id, context=HUMAN)
    service.set_draft_round(
        open_id,
        1,
        (Board(1, (o1, o2)), Board(2, (o3, o4))),
        context=HUMAN,
    )
    service.start_round(open_id, 1, context=HUMAN)
    service.record_game_result(open_id, 1, 1, 400, 350, context=HUMAN)
    service.record_game_result(open_id, 1, 2, 360, 340, context=HUMAN)
    service.create_round(open_id, context=HUMAN)
    service.set_draft_round(
        open_id,
        2,
        (Board(1, (o1, o3)), Board(2, (o2, o4))),
        context=HUMAN,
    )
    service.start_round(open_id, 2, context=HUMAN)
    service.record_game_result(open_id, 2, 1, 350, 350, context=HUMAN)
    service.record_game_result(open_id, 2, 2, 300, 350, context=HUMAN)

    partially_played = service.get_tournament()
    assert len(_division_named(partially_played, "Open").rounds) == 2
    assert _division_named(partially_played, "Intermediate").rounds == ()

    service.create_round(intermediate_id, context=HUMAN)
    first_intermediate = service.get_tournament()
    assert _round(first_intermediate, 1, division_index=1).number == 1
    service.set_draft_round(
        intermediate_id,
        1,
        (Board(1, (i1, i2)),),
        context=HUMAN,
    )
    service.start_round(intermediate_id, 1, context=HUMAN)
    service.record_game_result(intermediate_id, 1, 1, 450, 400, context=HUMAN)
    service.create_round(intermediate_id, context=HUMAN)
    service.set_draft_round(
        intermediate_id,
        2,
        (Board(1, (i2, i1)),),
        context=HUMAN,
    )
    service.start_round(intermediate_id, 2, context=HUMAN)
    service.record_game_result(intermediate_id, 2, 1, -10, 0, context=HUMAN)
    expected = service.complete_tournament(context=HUMAN)
    history = service.audit_history()
    repository.close()

    assert expected.status is TournamentStatus.COMPLETED
    assert [division.name for division in expected.divisions] == ["Open", "Intermediate"]
    assert [round_.number for round_ in expected.divisions[0].rounds] == [1, 2]
    assert [round_.number for round_ in expected.divisions[1].rounds] == [1, 2]
    assert all(
        round_.status is RoundStatus.COMPLETED
        for division in expected.divisions
        for round_ in division.rounds
    )
    assert _round(expected, 2, division_index=1).boards[0].outcome == GameOutcome(-10, 0)

    _reopen_equals(path, expected, history)
    _copy_and_reopen_equals(
        path,
        tmp_path / "completed-copied.db",
        expected,
        history,
    )


def test_repair_withdrawal_reentry_sequence_survives_reopen_with_audit(
    tmp_path: Path,
) -> None:
    path = tmp_path / "workflow.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(
        service,
        players=("P1", "P2", "P3", "P4", "P5"),
        planned_rounds=2,
    )
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    p4 = _player_named(tournament, "P4").id
    p5 = _player_named(tournament, "P5").id

    service.withdraw_player(p5, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    service.record_no_show(division_id, 1, 2, p4, context=HUMAN)
    assert _round(service.get_tournament(), 1).status is RoundStatus.COMPLETED

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        2,
        (
            Board(1, (p1, p3)),
            Board(2, (p2, p4)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 2, context=HUMAN)
    service.withdraw_player(p1, context=HUMAN)
    service.reinstate_player(p5, context=HUMAN)

    completed_board = _board(service.get_tournament(), 1, 1)
    service.repair_round(
        division_id,
        1,
        (completed_board, Board(2, (p3, p5))),
        (StandaloneOutcome(p4, StandaloneOutcomeKind.BYE, 100),),
        context=HUMAN,
    )
    expected = service.get_tournament()
    history = service.audit_history()
    repository.close()

    round_one = _round(expected, 1)
    round_two = _round(expected, 2)
    assert _player_named(expected, "P1").status is PlayerStatus.WITHDRAWN
    assert _player_named(expected, "P5").status is PlayerStatus.ACTIVE
    assert round_one.participants == tuple(sorted((p1, p2, p3, p4, p5), key=str))
    assert _board(expected, 1, 1) == completed_board
    assert _board(expected, 1, 2) == Board(2, (p3, p5))
    assert round_one.standalone_outcomes == (StandaloneOutcome(p4, StandaloneOutcomeKind.BYE, 100),)
    assert round_one.status is RoundStatus.IN_PROGRESS
    assert round_two.participants == tuple(sorted((p2, p3, p4), key=str))
    assert round_two.boards == (Board(2, (p2, p4)),)
    assert round_two.standalone_outcomes == (StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 100),)
    assert round_two.status is RoundStatus.IN_PROGRESS

    _reopen_equals(path, expected, history)
    _copy_and_reopen_equals(
        path,
        tmp_path / "workflow-copied.db",
        expected,
        history,
    )


def test_updates_preserve_existing_row_identity_and_only_remove_missing_rows(
    tmp_path: Path,
) -> None:
    path = tmp_path / "identity.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(
        service,
        players=("P1", "P2", "P3", "P4", "P5"),
        planned_rounds=1,
    )
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    p4 = _player_named(tournament, "P4").id
    p5 = _player_named(tournament, "P5").id

    def rowid(statement: str, parameters: tuple[object, ...]) -> int:
        connection = sqlite3.connect(path)
        try:
            row = connection.execute(statement, parameters).fetchone()
            assert row is not None
            return int(row[0])
        finally:
            connection.close()

    def maybe_rowid(statement: str, parameters: tuple[object, ...]) -> int | None:
        connection = sqlite3.connect(path)
        try:
            row = connection.execute(statement, parameters).fetchone()
            return None if row is None else int(row[0])
        finally:
            connection.close()

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        (StandaloneOutcome(p5, StandaloneOutcomeKind.BYE, 100),),
        context=HUMAN,
    )
    round_rowid = rowid(
        "SELECT rowid FROM rounds WHERE division_id = ? AND round_number = ?",
        (str(division_id), 1),
    )
    board_one_rowid = rowid(
        """
        SELECT rowid FROM boards
        WHERE division_id = ? AND round_number = ? AND board_number = ?
        """,
        (str(division_id), 1, 1),
    )
    standalone_rowid = rowid(
        """
        SELECT rowid FROM standalone_outcomes
        WHERE division_id = ? AND round_number = ? AND player_id = ?
        """,
        (str(division_id), 1, str(p5)),
    )

    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p3), first_player_id=p3),
            Board(3, (p2, p4)),
        ),
        (StandaloneOutcome(p5, StandaloneOutcomeKind.BYE, 125),),
        context=HUMAN,
    )
    assert (
        rowid(
            "SELECT rowid FROM rounds WHERE division_id = ? AND round_number = ?",
            (str(division_id), 1),
        )
        == round_rowid
    )
    assert (
        rowid(
            """
            SELECT rowid FROM boards
            WHERE division_id = ? AND round_number = ? AND board_number = ?
            """,
            (str(division_id), 1, 1),
        )
        == board_one_rowid
    )
    assert (
        maybe_rowid(
            """
            SELECT rowid FROM boards
            WHERE division_id = ? AND round_number = ? AND board_number = ?
            """,
            (str(division_id), 1, 2),
        )
        is None
    )
    assert (
        rowid(
            """
            SELECT rowid FROM standalone_outcomes
            WHERE division_id = ? AND round_number = ? AND player_id = ?
            """,
            (str(division_id), 1, str(p5)),
        )
        == standalone_rowid
    )

    service.start_round(division_id, 1, context=HUMAN)
    participant_rowid = rowid(
        """
        SELECT rowid FROM round_participants
        WHERE division_id = ? AND round_number = ? AND player_id = ?
        """,
        (str(division_id), 1, str(p1)),
    )
    service.record_game_result(division_id, 1, 1, 400, 300, context=HUMAN)
    outcome_rowid = rowid(
        """
        SELECT rowid FROM board_outcomes
        WHERE division_id = ? AND round_number = ? AND board_number = ?
        """,
        (str(division_id), 1, 1),
    )
    service.convert_game_to_bye_forfeit(
        division_id,
        1,
        1,
        p1,
        context=HUMAN,
    )
    assert (
        rowid(
            """
            SELECT rowid FROM board_outcomes
            WHERE division_id = ? AND round_number = ? AND board_number = ?
            """,
            (str(division_id), 1, 1),
        )
        == outcome_rowid
    )

    service.withdraw_player(p4, context=HUMAN)
    assert (
        rowid(
            """
            SELECT rowid FROM round_participants
            WHERE division_id = ? AND round_number = ? AND player_id = ?
            """,
            (str(division_id), 1, str(p1)),
        )
        == participant_rowid
    )
    assert (
        maybe_rowid(
            """
            SELECT rowid FROM round_participants
            WHERE division_id = ? AND round_number = ? AND player_id = ?
            """,
            (str(division_id), 1, str(p4)),
        )
        is None
    )
    assert (
        maybe_rowid(
            """
            SELECT rowid FROM boards
            WHERE division_id = ? AND round_number = ? AND board_number = ?
            """,
            (str(division_id), 1, 3),
        )
        is None
    )
    repository.close()


def test_failed_round_outcome_and_participant_write_rolls_back_with_audit(
    tmp_path: Path,
) -> None:
    path = tmp_path / "round-rollback.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    snapshot = service.get_tournament()
    history = service.audit_history()

    trigger_connection = sqlite3.connect(path, isolation_level=None)
    try:
        trigger_connection.execute(
            f"""
            CREATE TRIGGER fail_next_audit
            BEFORE INSERT ON audit_entries
            WHEN NEW.version = {snapshot.state_version + 1}
            BEGIN
                SELECT RAISE(ABORT, 'forced audit failure');
            END
            """
        )
    finally:
        trigger_connection.close()

    with pytest.raises(TournamentStorageError, match="Could not save"):
        service.record_game_result(division_id, 1, 1, 400, 300, context=HUMAN)
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history

    with pytest.raises(TournamentStorageError, match="Could not save"):
        service.withdraw_player(p4, context=HUMAN)
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history

    connection = sqlite3.connect(path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM boards").fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM board_outcomes").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM round_participants").fetchone() == (4,)
        assert connection.execute(
            "SELECT status FROM players WHERE id = ?",
            (str(p4),),
        ).fetchone() == ("active",)
        assert connection.execute("SELECT MAX(version) FROM audit_entries").fetchone() == (
            snapshot.state_version,
        )
    finally:
        connection.close()

    trigger_connection = sqlite3.connect(path, isolation_level=None)
    try:
        trigger_connection.execute("DROP TRIGGER fail_next_audit")
    finally:
        trigger_connection.close()

    updated = service.withdraw_player(p4, context=HUMAN)
    updated_history = service.audit_history()
    assert _player_named(updated, "Dan").status is PlayerStatus.WITHDRAWN
    repository.close()
    _reopen_equals(path, updated, updated_history)


def test_stale_save_with_round_outcome_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "stale-round.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament, division_id = _started_single_division(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    stale_base = service.get_tournament()
    latest = service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    latest_history = service.audit_history()
    alternate = stale_base.record_game_result(division_id, 1, 1, 300, 200)

    with pytest.raises(StaleStateError) as exc_info:
        repository.save(
            alternate,
            expected_version=stale_base.state_version,
            audit_entry=_audit_entry(
                alternate.state_version,
                operation="result.game.record",
            ),
        )

    assert exc_info.value.expected_version == stale_base.state_version
    assert exc_info.value.actual_version == latest.state_version
    assert repository.get() == latest
    assert _board(repository.get(), 1, 1).outcome == GameOutcome(400, 350)
    assert repository.audit_history() == latest_history
    repository.close()
    _reopen_equals(path, latest, latest_history)


def test_database_constraints_protect_round_board_and_outcome_shapes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "round-constraints.db"
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament = service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=2,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    tournament = service.add_division("Other", context=HUMAN)
    open_id = _division_named(tournament, "Open").id
    other_id = _division_named(tournament, "Other").id
    for name in ("P1", "P2", "P3", "P4"):
        tournament = service.add_player(open_id, confirmed_player(name), context=HUMAN)
    tournament = service.add_player(other_id, confirmed_player("X1"), context=HUMAN)
    tournament = service.start_tournament(context=HUMAN)
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    p4 = _player_named(tournament, "P4").id
    x1 = _player_named(tournament, "X1").id

    service.create_round(open_id, context=HUMAN)
    service.set_draft_round(
        open_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(open_id, 1, context=HUMAN)
    service.record_game_result(open_id, 1, 1, 400, 300, context=HUMAN)
    service.create_round(open_id, context=HUMAN)
    service.set_draft_round(
        open_id,
        2,
        (Board(1, (p1, p2)),),
        context=HUMAN,
    )
    repository.close()

    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        attempts: tuple[tuple[str, tuple[object, ...]], ...] = (
            (
                "UPDATE players SET status = 'ineligible' WHERE id = ?",
                (str(p1),),
            ),
            (
                "INSERT INTO rounds (division_id, round_number, started) VALUES (?, 0, 0)",
                (str(open_id),),
            ),
            (
                "INSERT INTO rounds (division_id, round_number, started) VALUES (?, 1, 1)",
                (str(open_id),),
            ),
            (
                """
                INSERT INTO round_participants (division_id, round_number, player_id)
                VALUES (?, 2, ?)
                """,
                (str(open_id), str(p1)),
            ),
            (
                """
                INSERT INTO round_participants (division_id, round_number, player_id)
                VALUES (?, 1, ?)
                """,
                (str(open_id), str(UUID(int=9999))),
            ),
            (
                """
                INSERT INTO boards (
                    division_id, round_number, board_number,
                    player_1_id, player_2_id, first_player_id
                ) VALUES (?, 1, 1, ?, ?, NULL)
                """,
                (str(open_id), str(p1), str(p2)),
            ),
            (
                """
                INSERT INTO boards (
                    division_id, round_number, board_number,
                    player_1_id, player_2_id, first_player_id
                ) VALUES (?, 99, 1, ?, ?, NULL)
                """,
                (str(open_id), str(p1), str(p2)),
            ),
            (
                """
                INSERT INTO boards (
                    division_id, round_number, board_number,
                    player_1_id, player_2_id, first_player_id
                ) VALUES (?, 2, 2, ?, ?, NULL)
                """,
                (str(open_id), str(p1), str(p1)),
            ),
            (
                """
                INSERT INTO boards (
                    division_id, round_number, board_number,
                    player_1_id, player_2_id, first_player_id
                ) VALUES (?, 2, 3, ?, ?, ?)
                """,
                (str(open_id), str(p1), str(p2), str(p3)),
            ),
            (
                """
                INSERT INTO boards (
                    division_id, round_number, board_number,
                    player_1_id, player_2_id, first_player_id
                ) VALUES (?, 2, 4, ?, ?, NULL)
                """,
                (str(open_id), str(x1), str(p2)),
            ),
            (
                """
                INSERT INTO board_outcomes (
                    division_id, round_number, board_number, outcome_type,
                    score_1, score_2, bye_player_id, bye_spread, forfeit_spread
                ) VALUES (?, 2, 1, 'game', 1, 2, NULL, NULL, NULL)
                """,
                (str(open_id),),
            ),
            (
                """
                INSERT INTO board_outcomes (
                    division_id, round_number, board_number, outcome_type,
                    score_1, score_2, bye_player_id, bye_spread, forfeit_spread
                ) VALUES (?, 1, 2, 'game', NULL, 300, NULL, NULL, NULL)
                """,
                (str(open_id),),
            ),
            (
                """
                INSERT INTO board_outcomes (
                    division_id, round_number, board_number, outcome_type,
                    score_1, score_2, bye_player_id, bye_spread, forfeit_spread
                ) VALUES (?, 1, 2, 'bye_forfeit', NULL, NULL, ?, 100, NULL)
                """,
                (str(open_id), str(p3)),
            ),
            (
                """
                INSERT INTO board_outcomes (
                    division_id, round_number, board_number, outcome_type,
                    score_1, score_2, bye_player_id, bye_spread, forfeit_spread
                ) VALUES (?, 1, 2, 'bye_forfeit', NULL, NULL, ?, 100, -100)
                """,
                (str(open_id), str(p1)),
            ),
            (
                """
                INSERT INTO board_outcomes (
                    division_id, round_number, board_number, outcome_type,
                    score_1, score_2, bye_player_id, bye_spread, forfeit_spread
                ) VALUES (?, 1, 99, 'game', 1, 2, NULL, NULL, NULL)
                """,
                (str(open_id),),
            ),
            (
                """
                INSERT INTO board_outcomes (
                    division_id, round_number, board_number, outcome_type,
                    score_1, score_2, bye_player_id, bye_spread, forfeit_spread
                ) VALUES (?, 1, 1, 'game', 1, 2, NULL, NULL, NULL)
                """,
                (str(open_id),),
            ),
            (
                """
                INSERT INTO board_outcomes (
                    division_id, round_number, board_number, outcome_type,
                    score_1, score_2, bye_player_id, bye_spread, forfeit_spread
                ) VALUES (?, 1, 2, 'win', 1, 2, NULL, NULL, NULL)
                """,
                (str(open_id),),
            ),
            (
                """
                INSERT INTO standalone_outcomes (
                    division_id, round_number, player_id, kind, spread
                ) VALUES (?, 2, ?, 'win', 100)
                """,
                (str(open_id), str(p3)),
            ),
            (
                """
                INSERT INTO standalone_outcomes (
                    division_id, round_number, player_id, kind, spread
                ) VALUES (?, 99, ?, 'bye', 100)
                """,
                (str(open_id), str(p3)),
            ),
            (
                """
                INSERT INTO standalone_outcomes (
                    division_id, round_number, player_id, kind, spread
                ) VALUES (?, 2, ?, 'bye', 100)
                """,
                (str(open_id), str(x1)),
            ),
            (
                "UPDATE rounds SET started = 0 WHERE division_id = ? AND round_number = 1",
                (str(open_id),),
            ),
        )
        for statement, parameters in attempts:
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement, parameters)
    finally:
        connection.close()


def test_corrupt_round_and_outcome_data_is_reported_as_invalid_file(
    tmp_path: Path,
) -> None:
    outcome_path = tmp_path / "corrupt-outcome.db"
    repository = SqliteTournamentRepository.create_file(outcome_path)
    service = _service(repository)
    tournament, division_id = _started_single_division(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 300, context=HUMAN)
    repository.close()

    connection = sqlite3.connect(outcome_path)
    try:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("UPDATE board_outcomes SET score_1 = NULL")
        connection.commit()
    finally:
        connection.close()

    with (
        SqliteTournamentRepository.open(outcome_path) as corrupted,
        pytest.raises(InvalidTournamentFileError, match="invalid"),
    ):
        corrupted.get()

    rounds_path = tmp_path / "corrupt-rounds.db"
    repository = SqliteTournamentRepository.create_file(rounds_path)
    service = _service(repository)
    _, division_id = _started_single_division(service, planned_rounds=2)
    service.create_round(division_id, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    repository.close()

    connection = sqlite3.connect(rounds_path)
    try:
        connection.execute("UPDATE rounds SET round_number = 3 WHERE round_number = 2")
        connection.commit()
    finally:
        connection.close()

    with (
        SqliteTournamentRepository.open(rounds_path) as corrupted,
        pytest.raises(InvalidTournamentFileError, match="invalid"),
    ):
        corrupted.get()


def _write_legacy_v2_database(path: Path) -> tuple[Tournament, tuple[AuditEntry, ...]]:
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        assert apply_migrations(connection, MIGRATIONS[:2]) == 2

        tournament_id = TournamentId(UUID(int=801))
        division_id = DivisionId(UUID(int=802))
        player_ids = tuple(PlayerId(UUID(int=number)) for number in range(811, 814))
        connection.execute(
            """
            INSERT INTO tournament (
                singleton, id, name, ruleset_identifier, ruleset_version,
                planned_rounds, status, state_version,
                default_bye_spread, default_forfeit_spread
            ) VALUES (1, ?, 'Legacy V2 Open', 'wespa', '0.1', 2, 'in_progress', 2, 75, -50)
            """,
            (str(tournament_id),),
        )
        connection.execute(
            """
            INSERT INTO divisions (id, tournament_id, name, display_order)
            VALUES (?, ?, 'Open', 0)
            """,
            (str(division_id), str(tournament_id)),
        )
        connection.executemany(
            """
            INSERT INTO players (
                id, division_id, display_number, name, wespa_id, rating, country, status
            ) VALUES (?, ?, ?, ?, NULL, NULL, NULL, 'active')
            """,
            (
                (str(player_ids[0]), str(division_id), 1, "Alice V2"),
                (str(player_ids[1]), str(division_id), 2, "Bob V2"),
                (str(player_ids[2]), str(division_id), 3, "Cara V2"),
            ),
        )
        connection.execute(
            """
            INSERT INTO rounds (division_id, round_number, started)
            VALUES (?, 1, 1)
            """,
            (str(division_id),),
        )
        connection.executemany(
            """
            INSERT INTO round_participants (division_id, round_number, player_id)
            VALUES (?, 1, ?)
            """,
            tuple((str(division_id), str(player_id)) for player_id in player_ids),
        )
        connection.execute(
            """
            INSERT INTO boards (
                division_id, round_number, board_number,
                player_1_id, player_2_id, first_player_id
            ) VALUES (?, 1, 1, ?, ?, ?)
            """,
            (str(division_id), str(player_ids[0]), str(player_ids[1]), str(player_ids[0])),
        )
        connection.execute(
            """
            INSERT INTO board_outcomes (
                division_id, round_number, board_number, outcome_type,
                score_1, score_2, bye_player_id, bye_spread, forfeit_spread
            ) VALUES (?, 1, 1, 'game', 400, 350, NULL, NULL, NULL)
            """,
            (str(division_id),),
        )
        connection.execute(
            """
            INSERT INTO standalone_outcomes (
                division_id, round_number, player_id, kind, spread
            ) VALUES (?, 1, ?, 'bye', 100)
            """,
            (str(division_id), str(player_ids[2])),
        )
        audit_rows = (
            (
                1,
                "2026-02-01T08:00:00+00:00",
                "tournament.create",
                "legacy-v2-director",
                "Legacy V2 Director",
                "human",
                '{"name":"Legacy V2 Open"}',
            ),
            (
                2,
                "2026-02-01T08:15:00+00:00",
                "result.game.record",
                "v2-director",
                "V2 Director",
                "human",
                '{"board_number":1,"score_1":400,"score_2":350}',
            ),
        )
        connection.executemany(
            """
            INSERT INTO audit_entries (
                version, timestamp, operation, actor_identifier,
                actor_display_name, source, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            audit_rows,
        )
    finally:
        connection.close()

    expected = Tournament(
        id=tournament_id,
        name="Legacy V2 Open",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=2,
        status=TournamentStatus.IN_PROGRESS,
        state_version=2,
        default_bye_spread=75,
        default_forfeit_spread=-50,
        divisions=(
            Division(
                id=division_id,
                name="Open",
                players=(
                    Player(player_ids[0], 1, PlayerDetails("Alice V2")),
                    Player(player_ids[1], 2, PlayerDetails("Bob V2")),
                    Player(player_ids[2], 3, PlayerDetails("Cara V2")),
                ),
                rounds=(
                    Round(
                        number=1,
                        boards=(
                            Board(
                                1,
                                (player_ids[0], player_ids[1]),
                                first_player_id=player_ids[0],
                                outcome=GameOutcome(400, 350),
                            ),
                        ),
                        standalone_outcomes=(
                            StandaloneOutcome(player_ids[2], StandaloneOutcomeKind.BYE, 100),
                        ),
                        participants=player_ids,
                    ),
                ),
            ),
        ),
    )
    history = (
        AuditEntry(
            version=1,
            timestamp=datetime(2026, 2, 1, 8, 0, tzinfo=UTC),
            operation="tournament.create",
            actor=Actor("legacy-v2-director", "Legacy V2 Director"),
            source=ChangeSource.HUMAN,
            details=(("name", "Legacy V2 Open"),),
        ),
        AuditEntry(
            version=2,
            timestamp=datetime(2026, 2, 1, 8, 15, tzinfo=UTC),
            operation="result.game.record",
            actor=Actor("v2-director", "V2 Director"),
            source=ChangeSource.HUMAN,
            details=(("board_number", 1), ("score_1", 400), ("score_2", 350)),
        ),
    )
    return expected, history


def test_schema_v2_file_migrates_to_v4_without_loss(tmp_path: Path) -> None:
    path = tmp_path / "legacy-v2.db"
    expected, history = _write_legacy_v2_database(path)

    with SqliteTournamentRepository.open(path) as repository:
        service = _service(repository)
        assert service.get_tournament() == expected
        assert service.audit_history() == history

    connection = sqlite3.connect(path)
    try:
        versions = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        provenance_rows = connection.execute(
            """
            SELECT ruleset_identifier, ruleset_version,
                   strategy_identifier, strategy_version, seed, input_snapshot
            FROM rounds
            """
        ).fetchall()
    finally:
        connection.close()

    assert [row[0] for row in versions] == [1, 2, 3, 4, 5, 6]
    assert provenance_rows == [(None, None, None, None, None, None)]


def test_pairing_provenance_round_trips_clears_replaces_and_preserves_row_identity(
    tmp_path: Path,
) -> None:
    path = tmp_path / "provenance.db"
    repository = SqliteTournamentRepository.create_file(path)
    seeded = _provenance_tournament()
    seed_history = _audit_entry(1, operation="test.seed")
    repository.create(seeded, seed_history)
    history = (seed_history,)

    def round_rowid() -> int:
        connection = sqlite3.connect(path)
        try:
            row = connection.execute(
                "SELECT rowid FROM rounds WHERE division_id = ? AND round_number = 1",
                (str(seeded.divisions[0].id),),
            ).fetchone()
            assert row is not None
            return int(row[0])
        finally:
            connection.close()

    original_rowid = round_rowid()
    assert repository.get() == seeded
    assert repository.audit_history() == history
    repository.close()

    _reopen_equals(path, seeded, history)
    _copy_and_reopen_equals(path, tmp_path / "provenance-copied.db", seeded, history)

    with SqliteTournamentRepository.open(path) as writable:
        cleared = _with_round_provenance(seeded, None, state_version=2)
        clear_audit = _audit_entry(2, operation="test.clear")
        writable.save(cleared, expected_version=1, audit_entry=clear_audit)
        cleared_history = (*history, clear_audit)
        assert writable.get() == cleared
        assert _round(writable.get(), 1).pairing_provenance is None
        assert writable.audit_history() == cleared_history
        assert round_rowid() == original_rowid

        replaced = _with_round_provenance(
            cleared,
            REPLACEMENT_PROVENANCE,
            state_version=3,
        )
        replace_audit = _audit_entry(3, operation="test.replace")
        writable.save(replaced, expected_version=2, audit_entry=replace_audit)
        replaced_history = (*cleared_history, replace_audit)
        assert writable.get() == replaced
        assert _round(writable.get(), 1).pairing_provenance == REPLACEMENT_PROVENANCE
        assert writable.audit_history() == replaced_history
        assert round_rowid() == original_rowid

    _reopen_equals(path, replaced, replaced_history)
    _copy_and_reopen_equals(
        path,
        tmp_path / "provenance-replaced-copied.db",
        replaced,
        replaced_history,
    )


def test_failed_provenance_write_rolls_back_state_and_audit(tmp_path: Path) -> None:
    path = tmp_path / "provenance-rollback.db"
    repository = SqliteTournamentRepository.create_file(path)
    seeded = _provenance_tournament()
    seed_history = _audit_entry(1, operation="test.seed")
    repository.create(seeded, seed_history)
    history = (seed_history,)
    updated = _with_round_provenance(
        seeded,
        REPLACEMENT_PROVENANCE,
        state_version=2,
    )

    trigger_connection = sqlite3.connect(path, isolation_level=None)
    try:
        trigger_connection.execute(
            """
            CREATE TRIGGER fail_provenance_audit
            BEFORE INSERT ON audit_entries
            WHEN NEW.version = 2
            BEGIN
                SELECT RAISE(ABORT, 'forced provenance audit failure');
            END
            """
        )
    finally:
        trigger_connection.close()

    with pytest.raises(TournamentStorageError, match="Could not save"):
        repository.save(
            updated,
            expected_version=1,
            audit_entry=_audit_entry(2, operation="test.replace"),
        )
    assert repository.get() == seeded
    assert repository.audit_history() == history

    trigger_connection = sqlite3.connect(path, isolation_level=None)
    try:
        trigger_connection.execute("DROP TRIGGER fail_provenance_audit")
    finally:
        trigger_connection.close()
    repository.close()
    _reopen_equals(path, seeded, history)


def test_stale_save_with_provenance_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "stale-provenance.db"
    repository = SqliteTournamentRepository.create_file(path)
    seeded = _provenance_tournament()
    seed_history = _audit_entry(1, operation="test.seed")
    repository.create(seeded, seed_history)
    latest = _with_round_provenance(
        seeded,
        REPLACEMENT_PROVENANCE,
        state_version=2,
    )
    latest_audit = _audit_entry(2, operation="test.replace")
    repository.save(latest, expected_version=1, audit_entry=latest_audit)
    latest_history = (seed_history, latest_audit)
    alternate = _with_round_provenance(
        seeded,
        None,
        state_version=2,
    )

    with pytest.raises(StaleStateError) as exc_info:
        repository.save(
            alternate,
            expected_version=1,
            audit_entry=_audit_entry(2, operation="test.clear"),
        )

    assert exc_info.value.expected_version == 1
    assert exc_info.value.actual_version == 2
    assert repository.get() == latest
    assert _round(repository.get(), 1).pairing_provenance == REPLACEMENT_PROVENANCE
    assert repository.audit_history() == latest_history
    repository.close()
    _reopen_equals(path, latest, latest_history)


def test_database_constraints_and_corruption_reject_invalid_pairing_provenance(
    tmp_path: Path,
) -> None:
    path = tmp_path / "provenance-constraints.db"
    repository = SqliteTournamentRepository.create_file(path)
    seeded = _provenance_tournament()
    repository.create(seeded, _audit_entry(1, operation="test.seed"))
    division_id = str(seeded.divisions[0].id)
    repository.close()

    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        attempts: tuple[tuple[str, tuple[object, ...]], ...] = (
            ("UPDATE rounds SET strategy_version = NULL", ()),
            ("UPDATE rounds SET ruleset_identifier = NULL", ()),
            ("UPDATE rounds SET ruleset_version = ''", ()),
            ("UPDATE rounds SET input_snapshot = '   '", ()),
            ("UPDATE rounds SET seed = 'not-an-integer'", ()),
            (
                """
                INSERT INTO rounds (division_id, round_number, started, strategy_identifier)
                VALUES (?, 2, 0, 'seeded_random')
                """,
                (division_id,),
            ),
            (
                """
                INSERT INTO rounds (
                    division_id, round_number, started,
                    ruleset_identifier, ruleset_version,
                    strategy_identifier, strategy_version, seed, input_snapshot
                ) VALUES (?, 2, 0, 'wespa', '0.1', 'seeded_random', '1', 'bad', '{}')
                """,
                (division_id,),
            ),
        )
        for statement, parameters in attempts:
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement, parameters)
        assert connection.execute(
            """
            SELECT ruleset_identifier, ruleset_version,
                   strategy_identifier, strategy_version, seed, input_snapshot
            FROM rounds WHERE division_id = ? AND round_number = 1
            """,
            (division_id,),
        ).fetchone() == (
            PROVENANCE.ruleset.identifier,
            PROVENANCE.ruleset.version,
            PROVENANCE.strategy_identifier,
            PROVENANCE.strategy_version,
            PROVENANCE.seed,
            PROVENANCE.input_snapshot,
        )
    finally:
        connection.close()

    corruptions = (
        "UPDATE rounds SET strategy_version = NULL",
        "UPDATE rounds SET input_snapshot = ''",
        "UPDATE rounds SET seed = 'not-an-integer'",
    )
    for index, statement in enumerate(corruptions):
        corrupt_path = tmp_path / f"provenance-corrupt-{index}.db"
        shutil.copyfile(path, corrupt_path)
        corrupt_connection = sqlite3.connect(corrupt_path)
        try:
            corrupt_connection.execute("PRAGMA ignore_check_constraints = ON")
            corrupt_connection.execute(statement)
            corrupt_connection.commit()
        finally:
            corrupt_connection.close()

        with (
            SqliteTournamentRepository.open(corrupt_path) as corrupted,
            pytest.raises(InvalidTournamentFileError, match="invalid"),
        ):
            corrupted.get()
