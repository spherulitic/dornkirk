import json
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
    TournamentService,
)
from dornkirk.domain import (
    Board,
    Division,
    DivisionId,
    DivisionPairingSchedule,
    GameOutcome,
    PairingProvenance,
    Player,
    PlayerId,
    PreparedPlan,
    Round,
    RoundPairingPolicy,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentStatus,
)
from dornkirk.domain import PlayerDetails as DomainPlayerDetails
from dornkirk.storage import (
    InvalidTournamentFileError,
    SqliteTournamentRepository,
    TournamentStorageError,
    UnsupportedSchemaError,
)
from dornkirk.storage.migrations import MIGRATIONS, apply_migrations
from dornkirk.tournament_plan import (
    ROUND_ROBIN_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    PlanPlayer,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    TournamentPlan,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef


def base_plan() -> TournamentPlan:
    players = (
        PlanPlayer("alice", PlanPlayerDetails("Alice", rating=1800)),
        PlanPlayer("bob", PlanPlayerDetails("Bob", rating=1700)),
        PlanPlayer("cara", PlanPlayerDetails("Cara", rating=1600)),
        PlanPlayer("dan", PlanPlayerDetails("Dan", rating=1500)),
        PlanPlayer("eve", PlanPlayerDetails("Eve", rating=1400)),
    )
    return TournamentPlan(
        name="Spring Open",
        planned_rounds=2,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=players,
        grouping=ExplicitGroupingConfig(
            divisions=(
                ExplicitDivisionConfig("open", "Open", ("alice", "bob", "cara")),
                ExplicitDivisionConfig("intermediate", "Intermediate", ("dan", "eve")),
            )
        ),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector(ranges=(RoundRange(1, 2),)),
                    strategy=ROUND_ROBIN_STRATEGY,
                    options=RoundRobinOptions(),
                ),
            )
        ),
    )


NOW = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
RULESET = RulesetRef("wespa", "0.1")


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


def _audit(version: int, operation: str) -> AuditEntry:
    return AuditEntry(
        version=version,
        timestamp=NOW,
        operation=operation,
        actor=HUMAN.actor,
        source=HUMAN.source,
    )


def _prepared_service(
    path: Path, plan: TournamentPlan | None = None
) -> tuple[SqliteTournamentRepository, TournamentService, Tournament]:
    repository = SqliteTournamentRepository.create_file(path)
    service = _service(repository)
    tournament = service.prepare_tournament(
        base_plan() if plan is None else plan,
        context=HUMAN,
    )
    return repository, service, tournament


def _schedule_rowid(path: Path, division_id: DivisionId, round_number: int) -> int:
    connection = sqlite3.connect(path)
    try:
        row = connection.execute(
            """
            SELECT rowid FROM pairing_schedule
            WHERE division_id = ? AND round_number = ?
            """,
            (str(division_id), round_number),
        ).fetchone()
        assert row is not None
        return int(row[0])
    finally:
        connection.close()


def _plan_player_rowid(path: Path, player_key: str) -> int:
    connection = sqlite3.connect(path)
    try:
        row = connection.execute(
            "SELECT rowid FROM prepared_plan_players WHERE player_key = ?",
            (player_key,),
        ).fetchone()
        assert row is not None
        return int(row[0])
    finally:
        connection.close()


def test_prepared_plan_and_schedule_round_trip_copy_and_reopen(tmp_path: Path) -> None:
    path = tmp_path / "prepared.db"
    repository, service, prepared = _prepared_service(path)
    history = service.audit_history()
    view = service.get_tournament_plan()
    assert prepared.prepared_plan is not None
    assert len(prepared.pairing_schedule) == 2
    assert repository.get() == prepared
    repository.close()

    with SqliteTournamentRepository.open(path) as reopened:
        reopened_service = _service(reopened)
        assert reopened_service.get_tournament() == prepared
        assert reopened_service.audit_history() == history
        assert reopened_service.get_tournament_plan() == view

    copied = tmp_path / "prepared-copied.db"
    shutil.copyfile(path, copied)
    assert copied.read_bytes() == path.read_bytes()
    with SqliteTournamentRepository.open(copied) as reopened_copy:
        reopened_service = _service(reopened_copy)
        assert reopened_service.get_tournament() == prepared
        assert reopened_service.audit_history() == history
        assert reopened_service.get_tournament_plan().export_toml() == view.export_toml()


def test_setup_adjustments_and_player_removal_persist_provenance_intact(tmp_path: Path) -> None:
    path = tmp_path / "adjusted.db"
    repository, service, prepared = _prepared_service(path)
    prepared_plan = prepared.prepared_plan
    assert prepared_plan is not None
    open_division = prepared.divisions[0]
    intermediate = prepared.divisions[1]
    removed = intermediate.players[0]
    removed_plan_key = next(
        key for key, player_id in prepared_plan.player_ids_by_key.items() if player_id == removed.id
    )

    service.rename_division(open_division.id, "Premier", context=HUMAN)
    service.reorder_divisions((intermediate.id, open_division.id), context=HUMAN)
    service.remove_player(removed.id, context=HUMAN)
    service.add_division("Novice", context=HUMAN)
    tournament = service.get_tournament()
    history = service.audit_history()
    repository.close()

    with SqliteTournamentRepository.open(path) as reopened:
        reopened_service = _service(reopened)
        assert reopened_service.get_tournament() == tournament
        assert reopened_service.audit_history() == history
        reopened_prepared = reopened_service.get_tournament().prepared_plan
        assert reopened_prepared == prepared_plan
        assert reopened_prepared is not None
        assert reopened_prepared.player_ids_by_key[removed_plan_key] == removed.id
        view = reopened_service.get_tournament_plan()
        assert view.prepared_plan == prepared_plan
        assert [entry.division_name for entry in view.missing_schedule] == ["Novice", "Novice"]
        assert view.divisions[0].key == "intermediate"
        assert view.divisions[0].players[0].key == "eve"
        assert view.divisions[1].key == "open"
        assert view.divisions[1].players[0].key == "alice"


def test_prepared_plan_and_schedule_update_clear_and_row_identity(tmp_path: Path) -> None:
    path = tmp_path / "identity.db"
    repository, _, prepared = _prepared_service(path)
    prepared_plan = prepared.prepared_plan
    assert prepared_plan is not None
    division_open = prepared.divisions[0]
    original_schedule_rowid = _schedule_rowid(path, division_open.id, 1)
    original_plan_player_rowid = _plan_player_rowid(path, "alice")

    updated_schedule = tuple(
        DivisionPairingSchedule(
            entry.division_id,
            tuple(
                RoundPairingPolicy(
                    policy.round_number,
                    "seeded_random",
                    "1",
                    '{"seed":99}',
                )
                if entry.division_id == division_open.id
                else policy
                for policy in entry.rounds
            ),
        )
        for entry in prepared.pairing_schedule
    )
    updated_plan = PreparedPlan.create(
        plan_version=1,
        canonical_json='{"plan_version":1,"changed":true}',
        player_ids_by_key=prepared_plan.player_ids_by_key,
        division_ids_by_key=prepared_plan.division_ids_by_key,
    )
    updated = replace(
        prepared,
        state_version=2,
        prepared_plan=updated_plan,
        pairing_schedule=updated_schedule,
    )
    repository.save(updated, expected_version=1, audit_entry=_audit(2, "test.plan.update"))
    assert repository.get() == updated
    assert _schedule_rowid(path, division_open.id, 1) == original_schedule_rowid
    assert _plan_player_rowid(path, "alice") == original_plan_player_rowid

    cleared = replace(
        updated,
        state_version=3,
        prepared_plan=None,
        pairing_schedule=(),
    )
    repository.save(cleared, expected_version=2, audit_entry=_audit(3, "test.plan.clear"))
    assert repository.get() == cleared
    assert repository.get().prepared_plan is None
    assert repository.get().pairing_schedule == ()
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM prepared_plan_players").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM prepared_plan_divisions").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM pairing_schedule").fetchone() == (0,)
        assert connection.execute(
            """
            SELECT prepared_plan_version, prepared_plan_json, prepared_plan_digest
            FROM tournament
            """
        ).fetchone() == (None, None, None)
    finally:
        connection.close()
    repository.close()


def test_prepared_plan_schedule_write_rolls_back_on_audit_failure(tmp_path: Path) -> None:
    path = tmp_path / "rollback.db"
    repository, _, prepared = _prepared_service(path)
    updated_schedule = tuple(
        DivisionPairingSchedule(
            entry.division_id,
            tuple(
                RoundPairingPolicy(policy.round_number, "seeded_random", "1", '{"seed":5}')
                for policy in entry.rounds
            ),
        )
        for entry in prepared.pairing_schedule
    )
    updated = replace(prepared, state_version=2, pairing_schedule=updated_schedule)
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute(
            """
            CREATE TRIGGER fail_plan_audit
            BEFORE INSERT ON audit_entries
            WHEN NEW.version = 2
            BEGIN
                SELECT RAISE(ABORT, 'forced plan audit failure');
            END
            """
        )
    finally:
        connection.close()

    with pytest.raises(TournamentStorageError, match="Could not save"):
        repository.save(updated, expected_version=1, audit_entry=_audit(2, "test.plan.update"))
    assert repository.get() == prepared
    assert [entry.version for entry in repository.audit_history()] == [1]
    assert repository.get().pairing_schedule == prepared.pairing_schedule

    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("DROP TRIGGER fail_plan_audit")
    finally:
        connection.close()
    repository.close()

    with SqliteTournamentRepository.open(path) as reopened:
        reopened_service = _service(reopened)
        assert reopened_service.get_tournament() == prepared
        assert reopened_service.get_tournament_plan().schedule_complete


def test_stale_plan_and_schedule_save_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "stale.db"
    repository, _, prepared = _prepared_service(path)
    updated_schedule = tuple(
        DivisionPairingSchedule(
            entry.division_id,
            tuple(
                RoundPairingPolicy(policy.round_number, "seeded_random", "1", '{"seed":8}')
                for policy in entry.rounds
            ),
        )
        for entry in prepared.pairing_schedule
    )
    latest = replace(prepared, state_version=2, pairing_schedule=updated_schedule)
    repository.save(latest, expected_version=1, audit_entry=_audit(2, "test.plan.update"))
    alternate = replace(prepared, state_version=2, prepared_plan=None, pairing_schedule=())

    with pytest.raises(StaleStateError) as error:
        repository.save(alternate, expected_version=1, audit_entry=_audit(2, "test.plan.clear"))
    assert error.value.expected_version == 1
    assert error.value.actual_version == 2
    assert repository.get() == latest
    assert repository.get().prepared_plan == prepared.prepared_plan
    assert repository.get().pairing_schedule == updated_schedule
    assert [entry.version for entry in repository.audit_history()] == [1, 2]
    repository.close()


def test_constraints_guard_plan_fields_mapping_rows_and_schedule(tmp_path: Path) -> None:
    path = tmp_path / "constraints.db"
    repository, _, prepared = _prepared_service(path)
    division_id = prepared.divisions[0].id
    tournament_id = str(prepared.id)
    repository.close()

    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        attempts: tuple[tuple[str, tuple[object, ...]], ...] = (
            ("UPDATE tournament SET prepared_plan_digest = NULL", ()),
            ("UPDATE tournament SET prepared_plan_json = NULL", ()),
            ("UPDATE tournament SET prepared_plan_version = 0", ()),
            ("UPDATE tournament SET prepared_plan_digest = 'bad'", ()),
            ("UPDATE tournament SET prepared_plan_json = 'not json'", ()),
            ("UPDATE tournament SET prepared_plan_version = NULL", ()),
            (
                """
                INSERT INTO prepared_plan_players (tournament_id, player_key, player_id)
                VALUES (?, 'alice', ?)
                """,
                (tournament_id, str(UUID(int=9999))),
            ),
            (
                """
                INSERT INTO pairing_schedule (
                    division_id, round_number, strategy_identifier,
                    strategy_version, options_json
                ) VALUES (?, 0, 'manual', '1', '{}')
                """,
                (str(division_id),),
            ),
            (
                """
                INSERT INTO pairing_schedule (
                    division_id, round_number, strategy_identifier,
                    strategy_version, options_json
                ) VALUES (?, 9, 'manual', '1', '[]')
                """,
                (str(division_id),),
            ),
            (
                """
                INSERT INTO pairing_schedule (
                    division_id, round_number, strategy_identifier,
                    strategy_version, options_json
                ) VALUES (?, 9, '  ', '1', '{}')
                """,
                (str(division_id),),
            ),
            (
                """
                INSERT INTO pairing_schedule (
                    division_id, round_number, strategy_identifier,
                    strategy_version, options_json
                ) VALUES (?, 9, 'manual', '1', '{}')
                """,
                (str(UUID(int=8888)),),
            ),
        )
        for statement, parameters in attempts:
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement, parameters)
        assert connection.execute(
            "SELECT COUNT(*) FROM pairing_schedule WHERE division_id = ?",
            (str(division_id),),
        ).fetchone() == (2,)
        connection.execute("DELETE FROM divisions WHERE id = ?", (str(division_id),))
        assert connection.execute(
            "SELECT COUNT(*) FROM pairing_schedule WHERE division_id = ?",
            (str(division_id),),
        ).fetchone() == (0,)
    finally:
        connection.close()


def test_constraints_reject_mapping_rows_without_plan_after_clear(tmp_path: Path) -> None:
    path = tmp_path / "no-plan.db"
    repository, _, prepared = _prepared_service(path)
    cleared = replace(
        prepared,
        state_version=2,
        prepared_plan=None,
        pairing_schedule=(),
    )
    repository.save(cleared, expected_version=1, audit_entry=_audit(2, "test.plan.clear"))
    repository.close()

    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO prepared_plan_players (tournament_id, player_key, player_id)
                VALUES (?, 'alice', ?)
                """,
                (str(prepared.id), str(UUID(int=7777))),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO prepared_plan_divisions (tournament_id, division_key, division_id)
                VALUES (?, 'open', ?)
                """,
                (str(prepared.id), str(UUID(int=7778))),
            )
    finally:
        connection.close()


def test_corrupt_prepared_plan_and_schedule_data_is_reported_as_invalid_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "corrupt.db"
    repository, _, _ = _prepared_service(path)
    repository.close()

    corruptions = (
        "UPDATE tournament SET prepared_plan_digest = '" + "0" * 64 + "'",
        "DELETE FROM prepared_plan_players WHERE player_key = 'alice'",
        "UPDATE tournament SET prepared_plan_json = NULL",
        "UPDATE pairing_schedule SET options_json = 'not-json'",
        "DELETE FROM prepared_plan_players",
    )
    for index, statement in enumerate(corruptions):
        corrupt_path = tmp_path / f"corrupt-{index}.db"
        shutil.copyfile(path, corrupt_path)
        connection = sqlite3.connect(corrupt_path)
        try:
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute(statement)
            connection.commit()
        finally:
            connection.close()
        with (
            SqliteTournamentRepository.open(corrupt_path) as corrupted,
            pytest.raises(InvalidTournamentFileError, match="invalid"),
        ):
            corrupted.get()


def test_schema_v3_file_migrates_to_v4_without_loss(tmp_path: Path) -> None:
    path = tmp_path / "legacy-v3.db"
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        assert apply_migrations(connection, MIGRATIONS[:3]) == 3
        tournament_id = TournamentId(UUID(int=501))
        division_id = DivisionId(UUID(int=502))
        player_ids = tuple(PlayerId(UUID(int=number)) for number in range(511, 514))
        connection.execute(
            """
            INSERT INTO tournament (
                singleton, id, name, ruleset_identifier, ruleset_version,
                planned_rounds, status, state_version,
                default_bye_spread, default_forfeit_spread
            ) VALUES (1, ?, 'Legacy V3 Open', 'wespa', '0.1', 2, 'in_progress', 2, 80, -40)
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
            tuple(
                (str(player_id), str(division_id), index, f"Player V3 {index}")
                for index, player_id in enumerate(player_ids, start=1)
            ),
        )
        connection.execute(
            """
            INSERT INTO rounds (
                division_id, round_number, started,
                ruleset_identifier, ruleset_version,
                strategy_identifier, strategy_version, seed, input_snapshot
            ) VALUES (?, 1, 1, 'wespa', '0.1', 'seeded_random', '1', 42, '{"seed":42}')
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
        connection.executemany(
            """
            INSERT INTO audit_entries (
                version, timestamp, operation, actor_identifier,
                actor_display_name, source, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    1,
                    "2026-03-01T08:00:00+00:00",
                    "tournament.create",
                    "v3-director",
                    "V3 Director",
                    "human",
                    '{"name":"Legacy V3 Open"}',
                ),
                (
                    2,
                    "2026-03-01T08:15:00+00:00",
                    "result.game.record",
                    "v3-director",
                    "V3 Director",
                    "human",
                    '{"board_number":1,"score_1":400,"score_2":350}',
                ),
            ),
        )
    finally:
        connection.close()

    expected_round = Round(
        number=1,
        boards=(
            Board(
                1,
                (player_ids[0], player_ids[1]),
                first_player_id=player_ids[0],
                outcome=GameOutcome(400, 350),
            ),
        ),
        standalone_outcomes=(StandaloneOutcome(player_ids[2], StandaloneOutcomeKind.BYE, 100),),
        participants=player_ids,
        pairing_provenance=PairingProvenance(
            ruleset=RULESET,
            strategy_identifier="seeded_random",
            strategy_version="1",
            input_snapshot='{"seed":42}',
            seed=42,
        ),
    )
    expected = Tournament(
        id=tournament_id,
        name="Legacy V3 Open",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=2,
        status=TournamentStatus.IN_PROGRESS,
        state_version=2,
        default_bye_spread=80,
        default_forfeit_spread=-40,
        divisions=(
            Division(
                id=division_id,
                name="Open",
                players=(
                    Player(player_ids[0], 1, DomainPlayerDetails("Player V3 1")),
                    Player(player_ids[1], 2, DomainPlayerDetails("Player V3 2")),
                    Player(player_ids[2], 3, DomainPlayerDetails("Player V3 3")),
                ),
                rounds=(expected_round,),
            ),
        ),
    )

    with SqliteTournamentRepository.open(path) as migrated:
        service = _service(migrated)
        loaded = service.get_tournament()
        assert loaded == expected
        view = service.get_tournament_plan()
        assert view.prepared_plan is None
        assert view.effective_plan is not None
        history = service.audit_history()
        assert history[0].operation == "tournament.create"
        assert history[1].operation == "result.game.record"

    connection = sqlite3.connect(path)
    try:
        versions = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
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
    assert plan_columns == (None, None, None)
    assert schedule_rows == []


def test_v4_schema_rejects_newer_history(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    repository, _, _ = _prepared_service(path)
    repository.close()
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            INSERT INTO schema_migrations (version, name, applied_at)
            VALUES (7, 'future schema', '2026-06-01T10:00:00+00:00')
            """
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(UnsupportedSchemaError) as error:
        SqliteTournamentRepository.open(path)
    assert (error.value.found_version, error.value.supported_version) == (7, 6)


def test_as_of_schedule_metadata_roundtrips_in_schema_v4_wrapper(tmp_path: Path) -> None:
    from dornkirk.tournament_plan import parse_plan_toml

    plan = parse_plan_toml(
        """plan_version = 1

[tournament]
name = "As-Of Storage Cup"
planned_rounds = 2
ruleset = { identifier = "wespa", version = "0.1" }

[[players]]
key = "alice"
name = "Alice"
rating = 1800

[[players]]
key = "bob"
name = "Bob"
rating = 1700

[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = ["alice", "bob"]

[[schedule]]
division = "open"
rounds = "1"
strategy = "swiss"
options = { allowed_repeats = 1 }

[[schedule]]
division = "open"
rounds = "2"
strategy = "swiss"
as_of_round = 1
options = { allowed_repeats = 1 }
"""
    )
    path = tmp_path / "as-of.db"
    repository, service, prepared = _prepared_service(path, plan)
    schedule = prepared.pairing_schedule[0]
    assert [policy.as_of_round for policy in schedule.rounds] == [None, 1]
    view = service.get_tournament_plan()
    assert view.effective_plan is not None
    exported = view.export_toml()
    repository.close()

    connection = sqlite3.connect(path)
    try:
        rows = connection.execute(
            """
            SELECT round_number, options_json FROM pairing_schedule
            ORDER BY round_number
            """
        ).fetchall()
        versions = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
    finally:
        connection.close()
    assert len(rows) == 2
    assert rows[0][1] == '{"allowed_repeats":1}'
    assert json.loads(rows[1][1]) == {
        "$dornkirk_schedule_policy": {
            "as_of_round": 1,
            "options": {"allowed_repeats": 1},
            "version": 1,
        }
    }
    assert [row[0] for row in versions] == [1, 2, 3, 4, 5, 6]

    copied = tmp_path / "as-of-copied.db"
    shutil.copyfile(path, copied)
    with SqliteTournamentRepository.open(copied) as reopened:
        reopened_service = _service(reopened)
        assert reopened_service.get_tournament() == prepared
        reopened_view = reopened_service.get_tournament_plan()
        assert reopened_view == view
        assert reopened_view.export_toml() == exported

    corrupt = tmp_path / "as-of-corrupt.db"
    shutil.copyfile(path, corrupt)
    connection = sqlite3.connect(corrupt)
    try:
        connection.execute(
            """
            UPDATE pairing_schedule
            SET options_json = ?
            WHERE round_number = 2
            """,
            (
                '{"$dornkirk_schedule_policy":'
                '{"version":2,"as_of_round":1,"options":{"allowed_repeats":1}}}',
            ),
        )
        connection.commit()
    finally:
        connection.close()
    with (
        SqliteTournamentRepository.open(corrupt) as corrupted,
        pytest.raises(InvalidTournamentFileError, match="invalid"),
    ):
        corrupted.get()
