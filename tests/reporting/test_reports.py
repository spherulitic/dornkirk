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
    names = tuple(path.name for path in first.files)
    assert names == (
        "index.html",
        "pairings-open-01.html",
        "standings-open.html",
        "scorecard-open-player1.html",
        "scorecard-open-player2.html",
        "scorecard-open-player3.html",
        "scorecard-open-player4.html",
    )
    assert tuple(path.name for path in second.files) == names
    for first_path, second_path in zip(first.files, second.files, strict=True):
        assert first_path.read_bytes() == second_path.read_bytes()
        assert b"http://" not in first_path.read_bytes()
    index = first.index.read_text(encoding="utf-8")
    assert "pairings-open-01.html" in index
    assert "standings-open.html" in index
    assert "scorecard-open-player1.html" in index
    pairings = first.pairings[0].read_text(encoding="utf-8")
    assert "Report Cup &lt;2026&gt;" in pairings
    assert "Round 1" in pairings
    assert 'href="index.html"' in pairings
    standings = first.standings[0].read_text(encoding="utf-8")
    assert "Player 2" in standings and "Forfeits" in standings
    scorecard = first.scorecards[0].read_text(encoding="utf-8")
    assert "Player 1" in scorecard and "WESPA 1" in scorecard
    assert "@media print" in scorecard
    assert first.overwritten == ()


def test_reports_overwrite_matching_files_and_rebuild_index_links(tmp_path: Path) -> None:
    service = TournamentService(InMemoryTournamentRepository())
    tournament = service.create_tournament(
        name="Overwrite Cup",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=2,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in ("Chris Lipe", "Bob"):
        tournament = service.add_player(division_id, confirmed_player(name), context=HUMAN)
    ids = [player.id for player in tournament.divisions[0].players]
    service.start_tournament(context=HUMAN)
    service.create_round(division_id, round_number=1, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        StrategyRef("manual", "1"),
        ManualOptions(boards=(ManualBoard((ids[0], ids[1]), ids[0]),)),
        context=HUMAN,
    )
    reports = tmp_path / "reports"
    first = write_tournament_reports(service.get_tournament(), reports)
    assert (reports / "pairings-open-01.html").is_file()
    assert (reports / "scorecard-open-chrislipe.html").is_file()
    first_index = (reports / "index.html").read_text(encoding="utf-8")
    assert "pairings-open-01.html" in first_index
    assert "pairings-open-02.html" not in first_index
    unrelated = reports / "notes.html"
    unrelated.write_text("keep", encoding="utf-8")
    (reports / "pairings-open-01.html").write_text("stale", encoding="utf-8")

    service.create_round(division_id, round_number=2, context=HUMAN)
    service.pair_round(
        division_id,
        2,
        StrategyRef("manual", "1"),
        ManualOptions(boards=(ManualBoard((ids[0], ids[1]), ids[0]),)),
        context=HUMAN,
    )
    second = write_tournament_reports(service.get_tournament(), reports)
    assert "pairings-open-01.html" in {path.name for path in second.overwritten}
    assert "index.html" in {path.name for path in second.overwritten}
    assert (reports / "pairings-open-02.html").is_file()
    assert "Round 1" in (reports / "pairings-open-01.html").read_text(encoding="utf-8")
    index = (reports / "index.html").read_text(encoding="utf-8")
    assert "pairings-open-01.html" in index
    assert "pairings-open-02.html" in index
    assert unrelated.read_text(encoding="utf-8") == "keep"
    assert index != first_index
    assert first.overwritten == ()


def test_report_slugs_handle_accents_punctuation_and_collisions(tmp_path: Path) -> None:
    service = TournamentService(InMemoryTournamentRepository())
    tournament = service.create_tournament(
        name="Slug Cup",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        context=HUMAN,
    )
    tournament = service.add_division("Open!", context=HUMAN)
    division_id = tournament.divisions[0].id
    for index, name in enumerate(("Chris Lipe", "Chris Lipe", "Renée O'Brien", "!!!"), start=1):
        tournament = service.add_player(
            division_id,
            confirmed_player(name, wespa_id=f"W{index}"),
            context=HUMAN,
        )
    paths = write_tournament_reports(tournament, tmp_path / "reports")
    assert tuple(path.name for path in paths.scorecards) == (
        "scorecard-open-chrislipe-1.html",
        "scorecard-open-chrislipe-2.html",
        "scorecard-open-reneeobrien.html",
        "scorecard-open-player-4.html",
    )
    assert (tmp_path / "reports" / "standings-open.html").is_file()
