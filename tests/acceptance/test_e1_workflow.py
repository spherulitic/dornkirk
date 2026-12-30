import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from dornkirk.application import (
    Actor,
    AuditEntry,
    ChangeSource,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import (
    Division,
    DivisionNotEmptyError,
    DivisionNotFoundError,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    Player,
    PlayerDetails,
    RulesetRef,
    Tournament,
    TournamentNotInSetupError,
    TournamentStatus,
)
from dornkirk.storage import SqliteTournamentRepository

HUMAN = RequestContext(Actor("local-director", "Local Tournament Director"), ChangeSource.HUMAN)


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


def _names(tournament: Tournament, division_name: str) -> list[str]:
    return [player.details.name for player in _division_named(tournament, division_name).players]


def _numbers(tournament: Tournament, division_name: str) -> list[int]:
    return [player.display_number for player in _division_named(tournament, division_name).players]


def test_e1_headless_workflow_survives_copy_and_reopen(tmp_path: Path) -> None:
    source_path = tmp_path / "spring-open.db"

    with SqliteTournamentRepository.create_file(source_path) as repository:
        service = TournamentService(repository)

        tournament = service.create_tournament(
            name="Dornkirk Spring Open",
            ruleset=RulesetRef("wespa", "2026.1"),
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
            PlayerDetails("Alice Example", "W1001", 1800, "USA"),
            display_number=1,
            context=HUMAN,
        )
        tournament = service.add_player(
            open_id,
            PlayerDetails("Bob Example", "W1002", 1700),
            display_number=3,
            context=HUMAN,
        )
        tournament = service.add_player(
            open_id,
            PlayerDetails("Eve Example", rating=1600),
            context=HUMAN,
        )
        tournament = service.add_player(
            intermediate_id,
            PlayerDetails("Cara Example", "W1004", 1550, "CAN"),
            display_number=1,
            context=HUMAN,
        )
        tournament = service.add_player(
            intermediate_id,
            PlayerDetails("Dana Example"),
            display_number=2,
            context=HUMAN,
        )
        tournament = service.add_player(
            novice_id,
            PlayerDetails("Frank Example", "W1006", 1400, "GBR"),
            display_number=1,
            context=HUMAN,
        )
        tournament = service.add_player(
            novice_id,
            PlayerDetails("Grace Example"),
            context=HUMAN,
        )

        bob = _player_named(tournament, "Bob Example")
        tournament = service.update_player(
            bob.id,
            PlayerDetails("Robert Example", "W1002", 1750, "GBR"),
            context=HUMAN,
        )
        grace = _player_named(tournament, "Grace Example")
        tournament = service.remove_player(grace.id, context=HUMAN)
        frank = _player_named(tournament, "Frank Example")
        tournament = service.move_player(frank.id, intermediate_id, context=HUMAN)
        dana = _player_named(tournament, "Dana Example")
        tournament = service.renumber_player(dana.id, 5, context=HUMAN)
        tournament = service.remove_division(novice_id, context=HUMAN)
        tournament = service.reorder_divisions((intermediate_id, open_id), context=HUMAN)
        tournament = service.reconfigure_tournament(
            name="Dornkirk Spring Finals",
            ruleset=RulesetRef("wespa", "2027.1"),
            planned_rounds=10,
            context=HUMAN,
        )

        before_invalid = service.get_tournament()
        history_before_invalid = service.audit_history()
        with pytest.raises(DuplicateError):
            service.add_player(
                open_id, PlayerDetails("Number One Again"), display_number=1, context=HUMAN
            )
        with pytest.raises(DivisionNotEmptyError):
            service.remove_division(open_id, context=HUMAN)
        with pytest.raises(DivisionNotFoundError):
            service.add_player(novice_id, PlayerDetails("No Division"), context=HUMAN)
        with pytest.raises(DuplicateError):
            service.renumber_player(dana.id, 1, context=HUMAN)
        with pytest.raises(InvalidTransitionError):
            service.complete_tournament(context=HUMAN)
        with pytest.raises(InvalidValueError):
            service.reconfigure_tournament(context=HUMAN)

        assert service.get_tournament() == before_invalid
        assert service.audit_history() == history_before_invalid

        started = service.start_tournament(context=HUMAN)
        assert started.status is TournamentStatus.IN_PROGRESS
        history_before_locked = service.audit_history()
        with pytest.raises(TournamentNotInSetupError):
            service.add_division("Late Division", context=HUMAN)
        with pytest.raises(TournamentNotInSetupError):
            service.remove_player(_player_named(started, "Alice Example").id, context=HUMAN)
        with pytest.raises(TournamentNotInSetupError):
            service.add_player(open_id, PlayerDetails("Late Entry"), context=HUMAN)
        assert service.get_tournament() == started
        assert service.audit_history() == history_before_locked

        completed = service.complete_tournament(context=HUMAN)
        final_tournament = service.get_tournament()
        final_history = service.audit_history()

    assert completed == final_tournament
    assert final_tournament.status is TournamentStatus.COMPLETED
    assert final_tournament.name == "Dornkirk Spring Finals"
    assert final_tournament.ruleset == RulesetRef("wespa", "2027.1")
    assert final_tournament.planned_rounds == 10
    assert [division.name for division in final_tournament.divisions] == [
        "Intermediate",
        "Open",
    ]
    assert _numbers(final_tournament, "Intermediate") == [1, 3, 5]
    assert _names(final_tournament, "Intermediate") == [
        "Cara Example",
        "Frank Example",
        "Dana Example",
    ]
    assert _numbers(final_tournament, "Open") == [1, 2, 3]
    assert _names(final_tournament, "Open") == [
        "Alice Example",
        "Eve Example",
        "Robert Example",
    ]
    assert _player_named(final_tournament, "Robert Example").details == PlayerDetails(
        "Robert Example", "W1002", 1750, "GBR"
    )

    assert isinstance(final_history, tuple)
    assert len(final_history) == final_tournament.state_version
    assert [entry.version for entry in final_history] == list(
        range(1, final_tournament.state_version + 1)
    )
    assert [entry.operation for entry in final_history[-2:]] == [
        "tournament.start",
        "tournament.complete",
    ]
    assert all(entry.actor == HUMAN.actor for entry in final_history)
    assert sorted(item.name for item in tmp_path.iterdir()) == [source_path.name]

    copy_path = tmp_path / "copied-tournament.db"
    shutil.copyfile(source_path, copy_path)
    with SqliteTournamentRepository.open(copy_path) as reopened_repository:
        reopened_service = TournamentService(reopened_repository)
        reopened_tournament = reopened_service.get_tournament()
        reopened_history: tuple[AuditEntry, ...] = reopened_service.audit_history()

    assert reopened_tournament == final_tournament
    assert reopened_tournament.state_version == final_tournament.state_version
    assert reopened_history == final_history
    assert [entry.version for entry in reopened_history] == list(
        range(1, final_tournament.state_version + 1)
    )


def test_headless_setup_example_runs_against_the_real_api(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    script = repository_root / "examples" / "headless_setup.py"
    database_path = tmp_path / "example.db"

    result = subprocess.run(
        [sys.executable, str(script), str(database_path)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Dornkirk Club Championship" in result.stdout
    with SqliteTournamentRepository.open(database_path) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        history = service.audit_history()

    assert tournament.status is TournamentStatus.IN_PROGRESS
    assert [division.name for division in tournament.divisions] == ["Open"]
    assert _names(tournament, "Open") == ["Alice Example", "Bob Example"]
    assert [entry.operation for entry in history] == [
        "tournament.create",
        "division.add",
        "player.add",
        "player.add",
        "tournament.start",
    ]
    assert len(history) == tournament.state_version
