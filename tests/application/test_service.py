from datetime import UTC, datetime
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    ChangeSource,
    InMemoryTournamentRepository,
    RequestContext,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    Division,
    DivisionId,
    DivisionNotEmptyError,
    DivisionNotFoundError,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    Player,
    PlayerId,
    PlayerNotFoundError,
    PlayerStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotInSetupError,
    TournamentNotReadyError,
    TournamentStatus,
)
from tests.support import confirmed_player

NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
ASSISTANT = RequestContext(Actor("assistant", "Dornkirk Assistant"), ChangeSource.ASSISTANT)
AUTOMATED = RequestContext(Actor("simulator", "Tournament Simulator"), ChangeSource.AUTOMATED)
RULESET = RulesetRef("wespa", "2026.1")


class FixedClock:
    def __init__(self, timestamp: datetime = NOW) -> None:
        self._timestamp = timestamp

    def now(self) -> datetime:
        return self._timestamp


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


def _new_service() -> tuple[TournamentService, InMemoryTournamentRepository]:
    repository = InMemoryTournamentRepository()
    service = TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )
    return service, repository


def _create(service: TournamentService, context: RequestContext = HUMAN) -> Tournament:
    return service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=8,
        context=context,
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


def _populated_service() -> tuple[TournamentService, Tournament]:
    service, _ = _new_service()
    tournament = _create(service)
    tournament = service.add_division("Open", context=HUMAN)
    tournament = service.add_division("Intermediate", context=HUMAN)
    open_id = _division_named(tournament, "Open").id
    intermediate_id = _division_named(tournament, "Intermediate").id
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
    return service, tournament


def _finish_tournament(service: TournamentService, tournament: Tournament) -> Tournament:
    for division in tournament.divisions:
        for round_number in range(1, tournament.planned_rounds + 1):
            current = service.get_tournament()
            division_now = _division_named(current, division.name)
            outcomes = tuple(
                StandaloneOutcome(player.id, StandaloneOutcomeKind.BYE, 100)
                for player in division_now.players
                if player.status is PlayerStatus.ACTIVE
            )
            tournament = service.create_round(division.id, context=HUMAN)
            tournament = service.set_draft_round(
                division.id, round_number, (), outcomes, context=HUMAN
            )
            tournament = service.start_round(division.id, round_number, context=HUMAN)
    return service.complete_tournament(context=HUMAN)


def test_create_tournament_records_initial_version_and_audit() -> None:
    service, repository = _new_service()

    tournament = _create(service)

    assert tournament.id == TournamentId(UUID(int=1001))
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 1
    assert tournament.divisions == ()
    assert service.get_tournament() is tournament

    history = service.audit_history()
    assert isinstance(history, tuple)
    assert len(history) == 1
    entry = history[0]
    assert entry.version == 1
    assert entry.timestamp == NOW
    assert entry.operation == "tournament.create"
    assert entry.actor == HUMAN.actor
    assert entry.source is ChangeSource.HUMAN
    assert entry.details_dict() == {
        "name": "Spring Open",
        "ruleset_identifier": "wespa",
        "ruleset_version": "2026.1",
        "planned_rounds": 8,
        "default_bye_spread": 100,
        "default_forfeit_spread": -100,
    }
    assert repository.audit_history() == history


def test_queries_before_creation_raise_not_found() -> None:
    service, _ = _new_service()

    with pytest.raises(TournamentNotFoundError):
        service.get_tournament()
    with pytest.raises(TournamentNotFoundError):
        service.audit_history()


def test_create_rejects_a_second_tournament_without_changing_state() -> None:
    service, _ = _new_service()
    first = _create(service)
    history = service.audit_history()

    with pytest.raises(TournamentAlreadyExistsError):
        _create(service, ASSISTANT)

    assert service.get_tournament() == first
    assert service.audit_history() == history


def test_queries_do_not_change_state_version_or_audit_history() -> None:
    service, _ = _populated_service()
    snapshot = service.get_tournament()
    history = service.audit_history()

    for _ in range(3):
        assert service.get_tournament() == snapshot
        assert service.audit_history() == history

    assert service.get_tournament().state_version == 6
    assert len(service.audit_history()) == 6


def test_full_workflow_has_one_versioned_audit_entry_per_operation() -> None:
    service, tournament = _populated_service()
    open_id = _division_named(tournament, "Open").id
    intermediate_id = _division_named(tournament, "Intermediate").id
    alice = _player_named(tournament, "Alice")
    bob = _player_named(tournament, "Bob")
    cara = _player_named(tournament, "Cara")

    reconfigured = service.reconfigure_tournament(
        name="Spring Finals",
        planned_rounds=1,
        context=ASSISTANT,
    )
    started = service.start_tournament(context=AUTOMATED)
    service.create_round(open_id, context=HUMAN)
    service.set_draft_round(open_id, 1, (Board(1, (alice.id, bob.id)),), context=HUMAN)
    service.start_round(open_id, 1, context=HUMAN)
    service.record_game_result(open_id, 1, 1, 400, 350, context=HUMAN)
    service.create_round(intermediate_id, context=HUMAN)
    service.set_draft_round(
        intermediate_id,
        1,
        (),
        (StandaloneOutcome(cara.id, StandaloneOutcomeKind.BYE, 100),),
        context=HUMAN,
    )
    service.start_round(intermediate_id, 1, context=HUMAN)
    completed = service.complete_tournament(context=HUMAN)

    assert tournament.state_version == 6
    assert reconfigured.state_version == 7
    assert started.state_version == 8
    assert completed.state_version == 16

    history = service.audit_history()
    assert [entry.version for entry in history] == list(range(1, 17))
    assert [entry.operation for entry in history] == [
        "tournament.create",
        "division.add",
        "division.add",
        "player.add",
        "player.add",
        "player.add",
        "tournament.reconfigure",
        "tournament.start",
        "round.create",
        "round.draft.replace",
        "round.start",
        "result.game.record",
        "round.create",
        "round.draft.replace",
        "round.start",
        "tournament.complete",
    ]
    assert all(entry.timestamp == NOW for entry in history)
    assert [entry.source for entry in history] == [
        ChangeSource.HUMAN,
        ChangeSource.HUMAN,
        ChangeSource.HUMAN,
        ChangeSource.HUMAN,
        ChangeSource.HUMAN,
        ChangeSource.HUMAN,
        ChangeSource.ASSISTANT,
        ChangeSource.AUTOMATED,
        *[ChangeSource.HUMAN] * 7,
        ChangeSource.HUMAN,
    ]
    assert history[6].actor == ASSISTANT.actor
    assert history[7].actor == AUTOMATED.actor
    assert history[7].details_dict() == {"status": "in_progress"}
    assert history[-1].details_dict() == {"status": "completed"}


def test_reconfigure_audits_only_supplied_fields() -> None:
    service, tournament = _populated_service()
    ruleset = RulesetRef("wespa", "2027.1")

    service.reconfigure_tournament(name="Autumn Open", ruleset=ruleset, context=HUMAN)
    service.reconfigure_tournament(planned_rounds=10, context=HUMAN)

    history = service.audit_history()
    assert history[-2].details_dict() == {
        "name": "Autumn Open",
        "ruleset_identifier": "wespa",
        "ruleset_version": "2027.1",
    }
    assert history[-1].details_dict() == {"planned_rounds": 10}
    current = service.get_tournament()
    assert current.name == "Autumn Open"
    assert current.ruleset == ruleset
    assert current.planned_rounds == 10
    assert current.state_version == tournament.state_version + 2


def test_auto_number_assigns_lowest_free_number_and_reuses_setup_gaps() -> None:
    service, _ = _new_service()
    tournament = _create(service)
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id

    first = service.add_player(division_id, confirmed_player("Alice"), context=HUMAN)
    service.add_player(
        division_id,
        confirmed_player("Bob"),
        display_number=3,
        context=HUMAN,
    )
    third = service.add_player(division_id, confirmed_player("Cara"), context=HUMAN)

    assert _player_named(first, "Alice").display_number == 1
    assert _player_named(third, "Cara").display_number == 2
    assert service.audit_history()[-1].details_dict()["display_number"] == 2

    alice_id = _player_named(third, "Alice").id
    removed = service.remove_player(alice_id, context=HUMAN)
    assert [player.display_number for player in removed.divisions[0].players] == [2, 3]

    reused = service.add_player(division_id, confirmed_player("Dana"), context=HUMAN)
    assert _player_named(reused, "Dana").display_number == 1
    assert service.audit_history()[-1].details_dict()["display_number"] == 1


def test_move_without_number_assigns_lowest_free_number_in_target_division() -> None:
    service, _ = _new_service()
    tournament = _create(service)
    tournament = service.add_division("Open", context=HUMAN)
    tournament = service.add_division("Intermediate", context=HUMAN)
    open_id = tournament.divisions[0].id
    intermediate_id = tournament.divisions[1].id
    service.add_player(open_id, confirmed_player("Alice"), display_number=1, context=HUMAN)
    service.add_player(intermediate_id, confirmed_player("Bob"), display_number=1, context=HUMAN)
    service.add_player(intermediate_id, confirmed_player("Cara"), display_number=3, context=HUMAN)
    alice_id = _player_named(service.get_tournament(), "Alice").id

    moved = service.move_player(alice_id, intermediate_id, context=HUMAN)

    assert _player_named(moved, "Alice").display_number == 2
    assert [player.details.name for player in _division_named(moved, "Open").players] == []
    assert service.audit_history()[-1].details_dict() == {
        "player_id": str(alice_id),
        "from_division_id": str(open_id),
        "to_division_id": str(intermediate_id),
        "display_number": 2,
    }


def test_auto_numbering_propagates_missing_object_errors_without_auditing() -> None:
    service, _ = _new_service()
    _create(service)
    tournament = service.add_division("Open", context=HUMAN)
    open_id = tournament.divisions[0].id
    tournament = service.add_player(open_id, confirmed_player("Alice"), context=HUMAN)
    alice_id = tournament.divisions[0].players[0].id
    unknown_division = DivisionId(UUID(int=9999))
    unknown_player = PlayerId(UUID(int=9999))
    history = service.audit_history()

    with pytest.raises(DivisionNotFoundError):
        service.add_player(unknown_division, confirmed_player("Bob"), context=HUMAN)
    with pytest.raises(PlayerNotFoundError):
        service.move_player(unknown_player, open_id, context=HUMAN)
    with pytest.raises(DivisionNotFoundError):
        service.move_player(alice_id, unknown_division, context=HUMAN)

    assert service.get_tournament() == tournament
    assert service.audit_history() == history


def test_division_operations_audit_identity_order_and_names() -> None:
    service, _ = _new_service()
    _create(service)
    tournament = service.add_division("Open", context=HUMAN)
    tournament = service.add_division("Intermediate", context=HUMAN)
    open_id = _division_named(tournament, "Open").id
    intermediate_id = _division_named(tournament, "Intermediate").id

    tournament = service.rename_division(open_id, "Premier", context=HUMAN)
    tournament = service.reorder_divisions((intermediate_id, open_id), context=HUMAN)
    tournament = service.add_division("Novice", context=HUMAN)
    novice_id = _division_named(tournament, "Novice").id
    tournament = service.remove_division(novice_id, context=HUMAN)

    assert [division.name for division in tournament.divisions] == [
        "Intermediate",
        "Premier",
    ]
    history = service.audit_history()
    assert [entry.operation for entry in history[1:]] == [
        "division.add",
        "division.add",
        "division.rename",
        "division.reorder",
        "division.add",
        "division.remove",
    ]
    assert history[3].details_dict() == {
        "division_id": str(open_id),
        "name": "Premier",
    }
    assert history[4].details_dict() == {
        "division_ids": (str(intermediate_id), str(open_id)),
    }
    assert history[6].details_dict() == {"division_id": str(novice_id)}


def test_player_update_move_renumber_and_remove_audit_details() -> None:
    service, tournament = _populated_service()
    open_id = _division_named(tournament, "Open").id
    intermediate_id = _division_named(tournament, "Intermediate").id
    alice = _player_named(tournament, "Alice")
    bob = _player_named(tournament, "Bob")
    cara = _player_named(tournament, "Cara")

    service.update_player(
        alice.id,
        confirmed_player("Alice Smith", "W1", 1850, "CAN"),
        context=HUMAN,
    )
    service.move_player(bob.id, intermediate_id, display_number=2, context=HUMAN)
    service.renumber_player(bob.id, 4, context=HUMAN)
    tournament = service.remove_player(cara.id, context=HUMAN)

    assert [division.id for division in tournament.divisions] == [open_id, intermediate_id]
    assert [player.display_number for player in _division_named(tournament, "Open").players] == [1]
    assert [player.display_number for player in tournament.divisions[1].players] == [4]
    assert _player_named(tournament, "Alice Smith").details == confirmed_player(
        "Alice Smith", "W1", 1850, "CAN"
    )

    history = service.audit_history()
    assert [entry.operation for entry in history[-4:]] == [
        "player.update",
        "player.move",
        "player.renumber",
        "player.remove",
    ]
    assert history[-4].details_dict() == {
        "player_id": str(alice.id),
        "name": "Alice Smith",
        "wespa_id": "W1",
        "rating": 1850,
        "country": "CAN",
    }
    assert history[-3].details_dict() == {
        "player_id": str(bob.id),
        "from_division_id": str(open_id),
        "to_division_id": str(intermediate_id),
        "display_number": 2,
    }
    assert history[-2].details_dict() == {
        "player_id": str(bob.id),
        "division_id": str(intermediate_id),
        "display_number": 4,
    }
    assert history[-1].details_dict() == {
        "player_id": str(cara.id),
        "division_id": str(intermediate_id),
    }


def test_start_tournament_refuses_incomplete_setup_without_auditing() -> None:
    service, _ = _new_service()
    tournament = _create(service)
    tournament = service.add_division("Open", context=HUMAN)
    history = service.audit_history()

    with pytest.raises(TournamentNotReadyError) as exc_info:
        service.start_tournament(context=HUMAN)

    assert exc_info.value.reasons == ("division 'Open' has no players",)
    assert service.get_tournament() == tournament
    assert service.audit_history() == history
    assert tournament.state_version == 2


def test_completed_tournament_refuses_roster_changes_without_auditing() -> None:
    service, tournament = _populated_service()
    tournament = service.reconfigure_tournament(planned_rounds=1, context=HUMAN)
    started = service.start_tournament(context=HUMAN)
    completed = _finish_tournament(service, started)
    history = service.audit_history()
    open_id = _division_named(completed, "Open").id

    with pytest.raises(TournamentNotInSetupError):
        service.add_player(open_id, confirmed_player("Dana"), context=HUMAN)

    assert service.get_tournament() == completed
    assert service.audit_history() == history
    assert completed.state_version == tournament.state_version + 8


def test_failed_operations_leave_state_version_and_audit_unchanged() -> None:
    service, tournament = _populated_service()
    open_id = _division_named(tournament, "Open").id
    bob = _player_named(tournament, "Bob")
    unknown_player = PlayerId(UUID(int=9001))
    history = service.audit_history()

    with pytest.raises(InvalidValueError):
        service.reconfigure_tournament(context=HUMAN)
    with pytest.raises(DuplicateError):
        service.add_division(" open ", context=HUMAN)
    with pytest.raises(DivisionNotEmptyError):
        service.remove_division(open_id, context=HUMAN)
    with pytest.raises(DuplicateError):
        service.add_player(
            open_id,
            confirmed_player("Dana"),
            display_number=1,
            context=HUMAN,
        )
    with pytest.raises(PlayerNotFoundError):
        service.update_player(unknown_player, confirmed_player("Unknown"), context=HUMAN)
    with pytest.raises(DuplicateError):
        service.renumber_player(bob.id, 1, context=HUMAN)
    with pytest.raises(InvalidTransitionError):
        service.complete_tournament(context=HUMAN)

    assert service.get_tournament() == tournament
    assert service.audit_history() == history
    assert tournament.state_version == 6


def test_service_defaults_produce_uuid4_identity_and_aware_timestamp() -> None:
    repository = InMemoryTournamentRepository()
    service = TournamentService(repository)

    tournament = _create(service)

    assert tournament.id.value.version == 4
    entry = service.audit_history()[0]
    assert entry.timestamp.tzinfo is not None
    assert entry.timestamp.utcoffset() is not None
