from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    ChangeSource,
    InMemoryTournamentRepository,
    RequestContext,
    TournamentService,
)
from dornkirk.application import registration as registration_module
from dornkirk.application.audit import AuditEntry
from dornkirk.application.registration import (
    PlayerRegistrationRequest,
    add_registered_players,
    resolve_wespa_players,
    verify_registered_player,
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
    TournamentNotReadyError,
    TournamentStatus,
    WespaValidationStatus,
)
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.wespa import WespaApiError, WespaPlayerRecord
from tests.support import FakePlayerDirectory

HUMAN = RequestContext(Actor("director", "Director"), ChangeSource.HUMAN)
RETRIEVED = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _FixedClock:
    def now(self) -> datetime:
        return RETRIEVED


def _record(
    player_id: str = "3039",
    name: str = "Alice Example",
    *,
    country: str = "USA",
    rating: int = 1777,
) -> WespaPlayerRecord:
    return WespaPlayerRecord(
        player_id,
        name,
        country,
        rating,
        f"https://wespa-api.example/v2/player/{player_id}",
    )


def _setup(
    repository: InMemoryTournamentRepository | None = None,
) -> tuple[TournamentService, DivisionId]:
    service = TournamentService(repository or InMemoryTournamentRepository())
    service.create_tournament(
        name="Registration Cup",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    return service, tournament.divisions[0].id


def _only_player(service: TournamentService) -> PlayerDetails:
    return service.get_tournament().divisions[0].players[0].details


def test_unique_exact_name_match_imports_canonical_verified_player_atomically() -> None:
    service, division_id = _setup()
    directory = FakePlayerDirectory((_record(), _record("4040", "Alicia Example")))
    request = PlayerRegistrationRequest(
        "  alice example ",
        rating=1200,
        country="CAN",
    )

    resolution = resolve_wespa_players(directory, (request,), clock=_FixedClock())[0]
    assert resolution.record == _record()
    assert directory.search_calls == ["alice example"]
    assert directory.lookup_calls == ["3039"]

    before = service.get_tournament()
    outcome = add_registered_players(
        service,
        division_id,
        (request,),
        (resolution,),
        context=HUMAN,
    )
    details = _only_player(service)
    assert outcome.tournament.state_version == before.state_version + 1
    assert details.name == "Alice Example"
    assert details.wespa_id == "3039"
    assert details.rating == 1777
    assert details.country == "USA"
    validation = details.wespa_validation
    assert validation.status is WespaValidationStatus.VERIFIED
    assert validation.source_url == "https://wespa-api.example/v2/player/3039"
    assert validation.retrieved_at == RETRIEVED
    assert validation.snapshot_digest == _record().snapshot_digest()
    assert len(service.audit_history()) == before.state_version + 1
    assert service.audit_history()[-1].operation == "player.add_verified"
    assert outcome.players[0].validation_status is WespaValidationStatus.VERIFIED


def test_explicit_wespa_id_is_authoritative_even_when_name_differs() -> None:
    service, division_id = _setup()
    directory = FakePlayerDirectory((_record("3039", "Alice Canonical"),))
    request = PlayerRegistrationRequest("Local Alias", wespa_id="3039", rating=1000)

    resolution = resolve_wespa_players(directory, (request,), clock=_FixedClock())[0]
    assert resolution.record == _record("3039", "Alice Canonical")
    assert directory.search_calls == []
    assert directory.lookup_calls == ["3039"]

    add_registered_players(service, division_id, (request,), (resolution,), context=HUMAN)
    details = _only_player(service)
    assert details.name == "Alice Canonical"
    assert details.wespa_id == "3039"
    assert details.rating == 1777
    assert details.wespa_validation.status is WespaValidationStatus.VERIFIED


def test_ambiguous_and_missing_matches_add_unverified_without_guessing() -> None:
    service, division_id = _setup()
    directory = FakePlayerDirectory(
        (
            _record("1", "Alice Example", rating=1800),
            _record("2", "Alice Example", rating=1700),
        )
    )
    request = PlayerRegistrationRequest("Alice Example", rating=1500, country="CAN")
    resolution = resolve_wespa_players(directory, (request,), clock=_FixedClock())[0]
    assert resolution.record is None
    assert len(resolution.candidates) == 2
    assert resolution.note is not None and "Multiple exact" in resolution.note
    assert directory.lookup_calls == []

    outcome = add_registered_players(
        service,
        division_id,
        (request,),
        (resolution,),
        context=HUMAN,
    )
    details = _only_player(service)
    assert details.name == "Alice Example"
    assert details.rating == 1500
    assert details.country == "CAN"
    assert details.wespa_validation.status is WespaValidationStatus.UNVERIFIED
    assert outcome.players[0].validation_status is WespaValidationStatus.UNVERIFIED
    assert len(outcome.players[0].candidates) == 2

    no_match_directory = FakePlayerDirectory((_record("9", "Someone Else"),))
    no_match = resolve_wespa_players(
        no_match_directory,
        (PlayerRegistrationRequest("New Player"),),
        clock=_FixedClock(),
    )[0]
    assert no_match.record is None
    assert no_match.candidates == ()
    assert no_match.note is not None and "No WESPA name match" in no_match.note


def test_outage_adds_unverified_and_bulk_resolution_stops_after_first_failure() -> None:
    service, division_id = _setup()
    directory = FakePlayerDirectory()
    directory.search_error = WespaApiError("WESPA API request failed: offline", url="https://x")
    requests = (
        PlayerRegistrationRequest("Alice", rating=1700),
        PlayerRegistrationRequest("Bob", rating=1600),
        PlayerRegistrationRequest("Cara", rating=1500),
    )

    resolutions = resolve_wespa_players(directory, requests, clock=_FixedClock())
    assert len(directory.search_calls) == 1
    assert all(resolution.record is None for resolution in resolutions)
    assert all(resolution.api_unavailable for resolution in resolutions)
    assert "offline" in (resolutions[0].error or "")
    assert "skipped" in (resolutions[1].error or "")

    outcome = add_registered_players(
        service,
        division_id,
        requests,
        resolutions,
        context=HUMAN,
    )
    assert outcome.api_unavailable is True
    assert outcome.verified_count == 0
    assert outcome.unverified_names == ("Alice", "Bob", "Cara")
    assert all(
        player.details.wespa_validation.status is WespaValidationStatus.UNVERIFIED
        for player in service.get_tournament().divisions[0].players
    )


def test_verify_existing_player_imports_exact_match_and_leaves_ambiguous_unchanged() -> None:
    service, division_id = _setup()
    tournament = service.add_player(
        division_id,
        PlayerDetails("Alice Example", rating=1500, country="CAN"),
        context=HUMAN,
    )
    player_id = tournament.divisions[0].players[0].id
    directory = FakePlayerDirectory((_record(),))

    outcome = verify_registered_player(
        service,
        player_id,
        directory,
        context=HUMAN,
        clock=_FixedClock(),
    )
    assert outcome.verified is True
    details = _only_player(service)
    assert details.name == "Alice Example"
    assert details.wespa_id == "3039"
    assert details.wespa_validation.status is WespaValidationStatus.VERIFIED

    ambiguous = FakePlayerDirectory(
        (
            _record("1", "Alice Example"),
            _record("2", "Alice Example"),
        )
    )
    before = service.get_tournament()
    # Verification of an already-verified player with an ambiguous name asks for a pick
    # and must not rewrite or clear the existing valid record.
    unresolved = verify_registered_player(
        service,
        player_id,
        ambiguous,
        context=HUMAN,
        wespa_id="",
        clock=_FixedClock(),
    )
    assert unresolved.verified is False
    assert service.get_tournament() == before


def test_start_requires_every_player_verified_or_confirmed_new() -> None:
    service, division_id = _setup()
    tournament = service.add_player(
        division_id,
        PlayerDetails("Unchecked"),
        context=HUMAN,
    )
    player_id = tournament.divisions[0].players[0].id

    with pytest.raises(TournamentNotReadyError) as error:
        service.start_tournament(context=HUMAN)
    message = str(error.value)
    assert "Unchecked" in message
    assert "unverified" in message
    assert "verify against WESPA" in message

    service.mark_player_new_unrated(player_id, context=HUMAN)
    started = service.start_tournament(context=HUMAN)
    assert started.status is TournamentStatus.IN_PROGRESS


def test_confirmed_new_or_verified_players_satisfy_start_and_legacy_in_progress_loads() -> None:
    service, division_id = _setup()
    tournament = service.add_player(
        division_id,
        PlayerDetails("Confirmed New"),
        context=HUMAN,
    )
    player_id = tournament.divisions[0].players[0].id
    service.mark_player_new_unrated(player_id, context=HUMAN)
    service.start_tournament(context=HUMAN)
    started = service.get_tournament()

    # Simulate loading an older in-progress file with an unverified player.
    legacy_unverified = replace(
        started.divisions[0].players[0],
        details=replace(
            started.divisions[0].players[0].details,
            wespa_validation=PlayerDetails("x").wespa_validation,
        ),
    )
    legacy = replace(
        started,
        divisions=(replace(started.divisions[0], players=(legacy_unverified,)),),
    )
    assert legacy.status is TournamentStatus.IN_PROGRESS
    assert legacy.divisions[0].players[0].details.wespa_validation.status is (
        WespaValidationStatus.UNVERIFIED
    )

    # A fresh started tournament with a verified player also satisfies the gate.
    verified_service, verified_division = _setup()
    directory = FakePlayerDirectory((_record(),))
    request = PlayerRegistrationRequest("Alice Example")
    resolution = resolve_wespa_players(directory, (request,), clock=_FixedClock())[0]
    add_registered_players(
        verified_service,
        verified_division,
        (request,),
        (resolution,),
        context=HUMAN,
    )
    assert verified_service.start_tournament(context=HUMAN).status is TournamentStatus.IN_PROGRESS


def test_registration_module_exposes_default_directory_factory() -> None:
    directory = registration_module.build_default_wespa_directory()
    assert hasattr(directory, "search_players")
    assert hasattr(directory, "lookup_player")


def test_sqlite_reopens_legacy_in_progress_tournament_with_unverified_player(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-in-progress.db"
    unverified = PlayerDetails("Legacy Unverified")
    legacy = Tournament(
        id=TournamentId(UUID(int=900)),
        name="Legacy In Progress",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        status=TournamentStatus.IN_PROGRESS,
        state_version=1,
        divisions=(
            Division(
                id=DivisionId(UUID(int=901)),
                name="Open",
                players=(Player(PlayerId(UUID(int=902)), 1, unverified),),
            ),
        ),
    )
    entry = AuditEntry(
        version=1,
        timestamp=RETRIEVED,
        operation="tournament.legacy",
        actor=Actor("legacy", "Legacy"),
        source=ChangeSource.HUMAN,
        details=(("name", "Legacy In Progress"),),
    )
    with SqliteTournamentRepository.create_file(path) as repository:
        repository.create(legacy, entry)
    with SqliteTournamentRepository.open(path) as repository:
        loaded = repository.get()
    assert loaded == legacy
    assert loaded.status is TournamentStatus.IN_PROGRESS
    assert (
        loaded.divisions[0].players[0].details.wespa_validation.status
        is WespaValidationStatus.UNVERIFIED
    )


def test_unique_partial_name_match_imports_verified_player() -> None:
    service, division_id = _setup()
    directory = FakePlayerDirectory(
        (
            _record("3039", "Alice Example", rating=1777),
            _record("4040", "Bob Example", rating=1700),
        )
    )
    request = PlayerRegistrationRequest("Alice", rating=1000, country="CAN")
    resolution = resolve_wespa_players(directory, (request,), clock=_FixedClock())[0]
    assert resolution.record == _record("3039", "Alice Example", rating=1777)
    assert resolution.note is not None and "partial" in resolution.note.lower()
    assert directory.search_calls == ["Alice"]
    assert directory.lookup_calls == ["3039"]

    outcome = add_registered_players(
        service,
        division_id,
        (request,),
        (resolution,),
        context=HUMAN,
    )
    details = _only_player(service)
    assert details.name == "Alice Example"
    assert details.wespa_id == "3039"
    assert details.rating == 1777
    assert details.country == "USA"
    assert details.wespa_validation.status is WespaValidationStatus.VERIFIED
    assert outcome.players[0].validation_status is WespaValidationStatus.VERIFIED


def test_multiple_partial_matches_return_capped_choices_without_guessing() -> None:
    service, division_id = _setup()
    directory = FakePlayerDirectory(
        (
            _record("1", "Bob Example", rating=1800),
            _record("2", "Bobby Tables", rating=1700),
        )
    )
    request = PlayerRegistrationRequest("Bob", rating=1500, country="CAN")
    resolution = resolve_wespa_players(directory, (request,), clock=_FixedClock())[0]
    assert resolution.record is None
    assert [candidate.player_id for candidate in resolution.candidates] == ["1", "2"]
    assert resolution.note is not None and "partial" in resolution.note.lower()
    assert directory.lookup_calls == []

    outcome = add_registered_players(
        service,
        division_id,
        (request,),
        (resolution,),
        context=HUMAN,
    )
    assert outcome.players[0].validation_status is WespaValidationStatus.UNVERIFIED
    assert len(outcome.players[0].candidates) == 2
    details = _only_player(service)
    assert details.name == "Bob"
    assert details.wespa_validation.status is WespaValidationStatus.UNVERIFIED


def test_more_than_five_partial_matches_report_too_many_without_choices() -> None:
    records = tuple(
        _record(str(index), f"Bob Player {index}", rating=1500 + index) for index in range(1, 7)
    )
    directory = FakePlayerDirectory(records)
    request = PlayerRegistrationRequest("Bob")
    resolution = resolve_wespa_players(directory, (request,), clock=_FixedClock())[0]
    assert resolution.record is None
    assert resolution.candidates == ()
    assert resolution.note is not None and "Too many partial" in resolution.note
    assert "6" in resolution.note
    assert directory.lookup_calls == []


def test_unique_exact_match_wins_over_other_partial_matches() -> None:
    directory = FakePlayerDirectory(
        (
            _record("1", "Alice Example", rating=1800),
            _record("2", "Alice Example Jr", rating=1700),
        )
    )
    resolution = resolve_wespa_players(
        directory,
        (PlayerRegistrationRequest("Alice Example"),),
        clock=_FixedClock(),
    )[0]
    assert resolution.record is not None
    assert resolution.record.player_id == "1"
    assert resolution.note is None
    assert directory.lookup_calls == ["1"]
