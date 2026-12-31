from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from dornkirk.application import (
    Actor,
    ChangeSource,
    InMemoryTournamentRepository,
    RequestContext,
    TournamentService,
)
from dornkirk.application.repository import TournamentRepository
from dornkirk.domain import (
    DivisionId,
    DuplicateError,
    PlayerDetails,
    PlayerId,
    RulesetRef,
    TournamentNotInSetupError,
    WespaValidationStatus,
)
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.wespa import WespaPlayerRecord

HUMAN = RequestContext(Actor("director", "Director"), ChangeSource.HUMAN)
RETRIEVED = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def _record(player_id: str = "3039", name: str = "Alice Canon") -> WespaPlayerRecord:
    return WespaPlayerRecord(
        player_id,
        name,
        "USA",
        1777,
        f"https://wespa-api.example/v2/player/{player_id}",
    )


def _setup(
    repository: TournamentRepository,
) -> tuple[TournamentService, DivisionId, PlayerId]:
    service = TournamentService(repository)
    tournament = service.create_tournament(
        name="Validation Cup",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    tournament = service.add_player(
        division_id, PlayerDetails("Alice Local", "W1", 1700, "CAN"), context=HUMAN
    )
    return service, division_id, tournament.divisions[0].players[0].id


def test_apply_wespa_record_imports_fields_audits_and_persists(tmp_path: Path) -> None:
    path = tmp_path / "validation.db"
    with SqliteTournamentRepository.create_file(path) as repository:
        service, _, player_id = _setup(repository)
        before = service.get_tournament()
        tournament = service.apply_wespa_player_record(
            player_id, _record(), context=HUMAN, retrieved_at=RETRIEVED
        )
        player = tournament.divisions[0].players[0]
        assert player.details.name == "Alice Canon"
        assert player.details.wespa_id == "3039"
        assert player.details.rating == 1777
        assert player.details.country == "USA"
        assert player.details.wespa_validation.status is WespaValidationStatus.VERIFIED
        source_url = player.details.wespa_validation.source_url
        assert source_url is not None
        assert source_url.endswith("/v2/player/3039")
        assert player.details.wespa_validation.retrieved_at == RETRIEVED
        assert len(player.details.wespa_validation.snapshot_digest or "") == 64
        assert tournament.state_version == before.state_version + 1
        entry = service.audit_history()[-1]
        details = entry.details_dict()
        assert entry.operation == "player.wespa_verify"
        assert details["wespa_validation_status"] == "verified"
        assert details["wespa_id"] == "3039"
        assert details["wespa_snapshot_digest"] == player.details.wespa_validation.snapshot_digest

    with SqliteTournamentRepository.open(path) as repository:
        reopened = TournamentService(repository).get_tournament()
        assert reopened.divisions[0].players[0].details == player.details


def test_confirm_new_unrated_clears_id_and_records_explicit_state() -> None:
    service, _, player_id = _setup(InMemoryTournamentRepository())
    tournament = service.mark_player_new_unrated(player_id, context=HUMAN)
    details = tournament.divisions[0].players[0].details
    assert details.name == "Alice Local"
    assert details.wespa_id is None
    assert details.wespa_validation.status is WespaValidationStatus.CONFIRMED_NEW
    assert details.wespa_validation.source_url is None
    assert service.audit_history()[-1].operation == "player.wespa_confirm_new"


def test_validation_rejects_duplicate_wespa_id_without_mutation() -> None:
    service, division_id, alice_id = _setup(InMemoryTournamentRepository())
    service.apply_wespa_player_record(alice_id, _record(), context=HUMAN, retrieved_at=RETRIEVED)
    tournament = service.add_player(division_id, PlayerDetails("Bob", "W2"), context=HUMAN)
    bob_id = tournament.divisions[0].players[1].id
    before = service.get_tournament()
    with pytest.raises(DuplicateError):
        service.apply_wespa_player_record(bob_id, _record(), context=HUMAN, retrieved_at=RETRIEVED)
    assert service.get_tournament() == before


def test_validation_requires_setup_stage() -> None:
    service, _, player_id = _setup(InMemoryTournamentRepository())
    service.mark_player_new_unrated(player_id, context=HUMAN)
    service.start_tournament(context=HUMAN)
    before = service.get_tournament()
    with pytest.raises(TournamentNotInSetupError):
        service.apply_wespa_player_record(
            player_id, _record(), context=HUMAN, retrieved_at=RETRIEVED
        )
    with pytest.raises(TournamentNotInSetupError):
        service.mark_player_new_unrated(player_id, context=HUMAN)
    assert service.get_tournament() == before
