from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from dornkirk import cli
from dornkirk.application import (
    Actor,
    ChangeSource,
    ManualBoard,
    ManualOptions,
    RequestContext,
    StrategyRef,
    TournamentService,
)
from dornkirk.domain import PlayerDetails, RulesetRef, WespaValidationStatus
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.wespa import WespaApiClient, WespaPlayerRecord

HUMAN = RequestContext(Actor("director", "Director"), ChangeSource.HUMAN)


def _record(number: int) -> WespaPlayerRecord:
    return WespaPlayerRecord(
        str(number),
        f"Player {number}",
        "USA",
        1700 if number > 100 else 1800 - number,
        f"https://wespa-api.example/v2/player/{number}",
    )


def _completed_database(path: Path) -> None:
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="CLI Open",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=1,
            context=HUMAN,
        )
        tournament = service.add_division("Open", context=HUMAN)
        division_id = tournament.divisions[0].id
        for name in ("Alice", "Bob"):
            tournament = service.add_player(division_id, PlayerDetails(name), context=HUMAN)
        ids = [player.id for player in tournament.divisions[0].players]
        for number, player_id in enumerate(ids, start=1):
            service.apply_wespa_player_record(
                player_id,
                _record(number),
                context=HUMAN,
                retrieved_at=datetime(2026, 6, 1, tzinfo=UTC),
            )
        service.start_tournament(context=HUMAN)
        service.create_round(division_id, context=HUMAN)
        service.pair_round(
            division_id,
            1,
            StrategyRef("manual", "1"),
            ManualOptions(
                boards=(ManualBoard((ids[0], ids[1]), ids[0]),),
            ),
            context=HUMAN,
        )
        service.start_round(division_id, 1, context=HUMAN)
        service.record_game_result(division_id, 1, 1, 440, 390, context=HUMAN)
        service.complete_tournament(context=HUMAN)


def _setup_database(path: Path) -> None:
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        tournament = service.create_tournament(
            name="Setup Cup",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=1,
            context=HUMAN,
        )
        tournament = service.add_division("Open", context=HUMAN)
        service.add_player(
            tournament.divisions[0].id,
            PlayerDetails("Local Name", "W1", 1700, "CAN"),
            context=HUMAN,
        )


def test_cli_reports_and_export_tou_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    database = tmp_path / "event.db"
    _completed_database(database)

    reports = tmp_path / "reports"
    assert cli.main(["reports", str(database), "--output", str(reports)]) == 0
    output = capsys.readouterr().out
    assert "pairings-open-01.html" in output
    assert "standings-open.html" in output
    assert "scorecard-open-player1.html" in output
    index_path = reports / "index.html"
    assert index_path.exists()
    assert (reports / "pairings-open-01.html").exists()
    assert (reports / "scorecard-open-player2.html").exists()
    assert "pairings-open-01.html" in index_path.read_text(encoding="utf-8")
    (reports / "pairings-open-01.html").write_text("stale", encoding="utf-8")
    assert cli.main(["reports", str(database), "--output", str(reports)]) == 0
    overwritten_output = capsys.readouterr().out
    assert "index.html" in overwritten_output
    assert "Round 1" in (reports / "pairings-open-01.html").read_text(encoding="utf-8")
    (tmp_path / "not-a-directory").write_text("file", encoding="utf-8")
    assert (
        cli.main(
            [
                "reports",
                str(database),
                "--output",
                str(tmp_path / "not-a-directory"),
            ]
        )
        == 1
    )
    assert "not a directory" in capsys.readouterr().err

    tou = tmp_path / "tou"
    assert (
        cli.main(
            [
                "export-tou",
                str(database),
                "--date",
                "31.12.2026",
                "--output",
                str(tou),
            ]
        )
        == 0
    )
    assert "OPEN.TOU" in capsys.readouterr().out
    content = (tou / "OPEN.TOU").read_text(encoding="utf-8")
    assert content.splitlines()[0] == "*M31.12.2026 CLI Open"
    assert "Player 1" in content and "2440" in content


def test_cli_wespa_verification_and_confirmed_new_commands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = tmp_path / "setup.db"
    _setup_database(database)

    record = _record(3039)
    monkeypatch.setattr(WespaApiClient, "lookup_player", lambda self, player_id: record)
    assert (
        cli.main(
            [
                "wespa-verify",
                str(database),
                "--division",
                "Open",
                "--player",
                "1",
                "--wespa-id",
                "3039",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Player 3039" in out and "USA" in out
    with SqliteTournamentRepository.open(database) as repository:
        details = TournamentService(repository).get_tournament().divisions[0].players[0].details
        assert details.wespa_id == "3039"
        assert details.wespa_validation.status is WespaValidationStatus.VERIFIED

    assert (
        cli.main(
            [
                "wespa-confirm-new",
                str(database),
                "--division",
                "Open",
                "--player",
                "1",
            ]
        )
        == 0
    )
    assert "new/unrated" in capsys.readouterr().out
    with SqliteTournamentRepository.open(database) as repository:
        details = TournamentService(repository).get_tournament().divisions[0].players[0].details
        assert details.wespa_id is None
        assert details.wespa_validation.status is WespaValidationStatus.CONFIRMED_NEW

    monkeypatch.setattr(
        WespaApiClient,
        "search_players",
        lambda self, name: (record,),
    )
    assert cli.main(["wespa-search", "Player"]) == 0
    search_out = capsys.readouterr().out
    assert "3039\tPlayer 3039\tUSA" in search_out
