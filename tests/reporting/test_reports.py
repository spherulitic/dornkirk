from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from dornkirk.application import (
    Actor,
    ChangeSource,
    InMemoryTournamentRepository,
    ManualBoard,
    ManualOptions,
    RequestContext,
    StrategyRef,
    TournamentService,
)
from dornkirk.application.reporting import build_report_bundle, write_tournament_reports
from dornkirk.domain import RulesetRef, Tournament
from dornkirk.wespa import WespaPlayerRecord
from tests.support import confirmed_player

HUMAN = RequestContext(Actor("director", "Director"), ChangeSource.HUMAN)


def _completed_tournament() -> Tournament:
    service = TournamentService(InMemoryTournamentRepository())
    tournament = service.create_tournament(
        name="Report Cup <2026>",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in ("Alice", "Bob", "Cara", "Dan"):
        tournament = service.add_player(division_id, confirmed_player(name), context=HUMAN)
    ids = [player.id for player in tournament.divisions[0].players]
    for number, player_id in enumerate(ids, start=1):
        tournament = service.apply_wespa_player_record(
            player_id,
            WespaPlayerRecord(
                str(number),
                f"Player {number}",
                "USA",
                1800 - number,
                f"https://wespa-api.example/v2/player/{number}",
            ),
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
            boards=(
                ManualBoard((ids[0], ids[1]), ids[0]),
                ManualBoard((ids[2], ids[3]), ids[3]),
            )
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 450, 400, context=HUMAN)
    service.record_no_show(division_id, 1, 2, ids[3], context=HUMAN)
    return service.complete_tournament(context=HUMAN)


def test_report_bundle_uses_official_standings_pairings_and_scorecards() -> None:
    tournament = _completed_tournament()
    bundle = build_report_bundle(tournament)
    assert bundle.tournament_name == "Report Cup <2026>"
    assert bundle.ruleset == "wespa 0.1"
    pairings = bundle.pairings[0]
    assert pairings.rounds[0].boards[0].result == "#1 Player 1 450-400 #2 Player 2"
    assert "bye (+100)" in pairings.rounds[0].boards[1].result
    standings = bundle.standings[0]
    assert [row.player for row in standings.rows] == [
        "#3 Player 3",
        "#1 Player 1",
        "#2 Player 2",
        "#4 Player 4",
    ]
    alice_card = next(card for card in bundle.scorecards if card.player_name == "Player 1")
    assert alice_card.validation == "verified"
    assert alice_card.rounds[0].result == "Win"
    assert alice_card.rounds[0].score == "450-400"
    cara_card = next(card for card in bundle.scorecards if card.player_name == "Player 3")
    assert cara_card.rounds[0].result == "Bye"
    assert cara_card.rounds[0].score == "+100"


def test_reports_render_self_contained_html_deterministically(tmp_path: Path) -> None:
    tournament = _completed_tournament()
    first = write_tournament_reports(tournament, tmp_path / "first")
    second = write_tournament_reports(tournament, tmp_path / "second")
    assert first.index.name == "index.html"
    assert first.pairings.name == "pairings.html"
    assert first.standings.name == "standings.html"
    assert first.scorecards.name == "scorecards.html"
    for first_path, second_path in zip(
        (first.index, first.pairings, first.standings, first.scorecards),
        (second.index, second.pairings, second.standings, second.scorecards),
        strict=True,
    ):
        assert first_path.read_bytes() == second_path.read_bytes()
        assert b"http://" not in first_path.read_bytes()
    pairings = first.pairings.read_text(encoding="utf-8")
    assert "Report Cup &lt;2026&gt;" in pairings
    assert "Round 1" in pairings
    standings = first.standings.read_text(encoding="utf-8")
    assert "Player 2" in standings and "Forfeits" in standings
    scorecards = first.scorecards.read_text(encoding="utf-8")
    assert "Player 1" in scorecards and "WESPA 1" in scorecards
    assert "@media print" in scorecards
