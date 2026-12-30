from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    AuditDetails,
    AuditEntry,
    ChangeSource,
    InMemoryTournamentRepository,
    RepositoryInvariantError,
    RequestContext,
    StaleStateError,
    SystemClock,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    Uuid4IdGenerator,
)
from dornkirk.domain import RulesetRef, Tournament, TournamentId

NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
ACTOR = Actor("director", "Tournament Director")
HUMAN = RequestContext(ACTOR, ChangeSource.HUMAN)


def _new_tournament() -> Tournament:
    return Tournament.create(
        id=TournamentId(UUID(int=1)),
        name="Spring Open",
        ruleset=RulesetRef("wespa", "2026.1"),
        planned_rounds=8,
    )


def _entry(
    version: int,
    *,
    operation: str = "test.operation",
    details: AuditDetails = (),
    timestamp: datetime = NOW,
    context: RequestContext = HUMAN,
) -> AuditEntry:
    return AuditEntry(
        version=version,
        timestamp=timestamp,
        operation=operation,
        actor=context.actor,
        source=context.source,
        details=details,
    )


def test_actor_trims_identifier_and_display_name() -> None:
    actor = Actor("  director  ", "  Tournament Director  ")

    assert actor.identifier == "director"
    assert actor.display_name == "Tournament Director"


@pytest.mark.parametrize(("identifier", "display_name"), [("", "Director"), ("x", "  ")])
def test_actor_rejects_blank_fields(identifier: str, display_name: str) -> None:
    with pytest.raises(ValueError):
        Actor(identifier, display_name)


def test_audit_entry_trims_operation_and_exposes_details_mapping() -> None:
    entry = _entry(3, operation="  player.add  ", details=(("player_id", "p1"), ("rating", 1800)))

    assert entry.operation == "player.add"
    assert entry.details_dict() == {"player_id": "p1", "rating": 1800}


def test_audit_entry_requires_a_timezone_aware_timestamp() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _entry(1, timestamp=datetime(2026, 1, 15, 9, 30))


def test_audit_entry_accepts_a_non_utc_aware_timestamp() -> None:
    timestamp = datetime(2026, 1, 15, 10, 30, tzinfo=UTC).astimezone(timezone(timedelta(hours=2)))

    entry = _entry(1, timestamp=timestamp)

    assert entry.timestamp == timestamp


@pytest.mark.parametrize("version", [0, -1, True])
def test_audit_entry_rejects_non_positive_versions(version: int) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        _entry(version)


def test_audit_entry_rejects_blank_operation() -> None:
    with pytest.raises(ValueError, match="operation"):
        _entry(1, operation="   ")


def test_audit_entry_rejects_empty_and_duplicate_detail_keys() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        _entry(1, details=(("", "value"),))
    with pytest.raises(ValueError, match="duplicate"):
        _entry(1, details=(("name", "Alice"), ("name", "Bob")))


def test_system_clock_returns_an_aware_timestamp() -> None:
    now = SystemClock().now()

    assert now.tzinfo is not None
    assert now.utcoffset() is not None


def test_uuid_generator_produces_typed_uuid4_identifiers() -> None:
    generator = Uuid4IdGenerator()

    tournament_id = generator.new_tournament_id()
    division_id = generator.new_division_id()
    player_id = generator.new_player_id()

    assert tournament_id.value.version == 4
    assert division_id.value.version == 4
    assert player_id.value.version == 4
    assert len({tournament_id.value, division_id.value, player_id.value}) == 3


def test_repository_round_trip_and_creation_audit() -> None:
    repository = InMemoryTournamentRepository()
    tournament = _new_tournament()
    entry = _entry(1)

    repository.create(tournament, entry)

    assert repository.get() == tournament
    assert repository.audit_history() == (entry,)


def test_repository_queries_before_creation_raise_not_found() -> None:
    repository = InMemoryTournamentRepository()

    with pytest.raises(TournamentNotFoundError):
        repository.get()
    with pytest.raises(TournamentNotFoundError):
        repository.audit_history()
    with pytest.raises(TournamentNotFoundError):
        repository.save(_new_tournament(), expected_version=0, audit_entry=_entry(1))


def test_repository_rejects_a_second_creation_without_changing_state() -> None:
    repository = InMemoryTournamentRepository()
    tournament = _new_tournament()
    first_entry = _entry(1)
    repository.create(tournament, first_entry)

    with pytest.raises(TournamentAlreadyExistsError):
        repository.create(tournament, _entry(1, operation="other"))

    assert repository.get() == tournament
    assert repository.audit_history() == (first_entry,)


def test_repository_rejects_inconsistent_initial_writes() -> None:
    repository = InMemoryTournamentRepository()
    later_state = _new_tournament().reconfigure(name="Changed")

    with pytest.raises(RepositoryInvariantError, match="start at state version 1"):
        repository.create(later_state, _entry(2))
    with pytest.raises(RepositoryInvariantError, match="creation audit entry"):
        repository.create(_new_tournament(), _entry(2))

    with pytest.raises(TournamentNotFoundError):
        repository.get()


def test_repository_save_updates_state_and_appends_audit() -> None:
    repository = InMemoryTournamentRepository()
    first = _new_tournament()
    second = first.reconfigure(name="Autumn Open")
    repository.create(first, _entry(1))

    repository.save(second, expected_version=1, audit_entry=_entry(2))

    assert repository.get() == second
    assert [entry.version for entry in repository.audit_history()] == [1, 2]


def test_repository_rejects_stale_save_atomically() -> None:
    repository = InMemoryTournamentRepository()
    first = _new_tournament()
    second = first.reconfigure(name="Autumn Open")
    repository.create(first, _entry(1))
    repository.save(second, expected_version=1, audit_entry=_entry(2))
    third = second.reconfigure(name="Winter Open")

    with pytest.raises(StaleStateError) as exc_info:
        repository.save(third, expected_version=1, audit_entry=_entry(3))

    assert exc_info.value.expected_version == 1
    assert exc_info.value.actual_version == 2
    assert repository.get() == second
    assert [entry.version for entry in repository.audit_history()] == [1, 2]


def test_repository_rejects_inconsistent_successor_versions() -> None:
    repository = InMemoryTournamentRepository()
    first = _new_tournament()
    second = first.reconfigure(name="Autumn Open")
    third = second.reconfigure(name="Winter Open")
    repository.create(first, _entry(1))

    with pytest.raises(RepositoryInvariantError, match="Expected new state version 2"):
        repository.save(third, expected_version=1, audit_entry=_entry(3))
    with pytest.raises(RepositoryInvariantError, match="audit entry version"):
        repository.save(second, expected_version=1, audit_entry=_entry(3))

    assert repository.get() == first
    assert [entry.version for entry in repository.audit_history()] == [1]
