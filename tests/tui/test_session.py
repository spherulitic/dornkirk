"""Tests for the UI-agnostic TUI session/controller boundary (no Textual needed)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from dornkirk.application import (
    Actor,
    AuditEntry,
    ChangeSource,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import RoundStatus, Tournament, TournamentStatus
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tui import (
    DisconnectedAssistant,
    PlayerEntry,
    SessionError,
    TournamentSession,
    parse_player_lines,
)
from tests.tui.helpers import (
    create_main_fixture,
    create_no_division_fixture,
    create_unsupported_ruleset_fixture,
    create_zero_round_fixture,
)


@dataclass(frozen=True)
class FakeAssistant:
    available: bool = True
    status_text: str = "Fake assistant ready (no provider calls)"


def _is_open(session: TournamentSession) -> bool:
    return session.is_open


def _selected_round(session: TournamentSession) -> int | None:
    return session.selected_round_number


def _read_state(path: Path) -> tuple[Tournament, tuple[AuditEntry, ...]]:
    with SqliteTournamentRepository.open(path) as repository:
        service = TournamentService(repository)
        return service.get_tournament(), service.audit_history()


def test_session_opens_existing_fixture_and_views_match_application_queries(
    tmp_path: Path,
) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)
    session = TournamentSession()
    try:
        session.open_tournament(path)
        assert session.is_open
        assert isinstance(session.assistant, DisconnectedAssistant)
        assert session.assistant_available is False
        assert "disconnected" in session.assistant_status

        with SqliteTournamentRepository.open(path) as repository:
            service = TournamentService(repository)
            tournament = service.get_tournament()
            open_division = tournament.divisions[0]
            open_rounds = service.get_division_rounds(open_division.id)
            open_standings = service.get_division_standings(open_division.id)

        header = session.header()
        assert header.tournament_name == "TUI Invitational"
        assert header.status == TournamentStatus.IN_PROGRESS.value
        assert header.state_version == tournament.state_version
        assert header.ruleset == "wespa 0.1"
        assert header.planned_rounds == 3
        assert header.division_name == "Open"
        assert header.division_position == "1/3"
        assert header.round_label == "Round 3/3 (in_progress)"
        assert header.artifact_hint is None
        assert header.assistant_available is False

        assert [choice.name for choice in session.division_choices()] == [
            "Open",
            "Intermediate",
            "Novice",
        ]
        assert [choice.player_count for choice in session.division_choices()] == [3, 2, 1]
        assert [choice.round_count for choice in session.division_choices()] == [3, 1, 0]
        assert [choice.number for choice in session.round_choices()] == [1, 2, 3]
        assert [choice.status for choice in session.round_choices()] == [
            "completed",
            "draft",
            "in_progress",
        ]

        roster = session.roster_view()
        assert roster.division_name == "Open"
        assert roster.message == ""
        assert [(row.display_number, row.player_name, row.status) for row in roster.rows] == [
            (1, "Alice", "active"),
            (2, "Bob", "active"),
            (3, "Cara", "active"),
        ]
        assert roster.rows[0].details == "Rating 1800 · USA · WESPA W1"
        assert roster.rows[1].details == "Rating 1700 · RSA · WESPA W2"
        assert roster.rows[2].details == "Rating 1600 · GBR · WESPA W3"

        # Default selection is the latest round (round 3, in progress).
        pairings = session.pairings_view()
        assert pairings.round_number == 3
        assert pairings.round_status == "in_progress"
        assert pairings.provenance == "none (manual draft or unstarted round)"
        assert pairings.message == ""
        assert len(pairings.boards) == 1
        board = pairings.boards[0]
        assert board.board_number == 1
        assert board.player_1 == "2 Bob"
        assert board.player_2 == "3 Cara"
        assert board.first == "2 Bob"
        assert board.outcome == "-"
        assert board.status == "unresolved"
        assert [(row.kind, row.player, row.spread) for row in pairings.standalone] == [
            ("bye", "1 Alice", "+100")
        ]

        # Round 2: seeded-random draft with provenance and standalone bye.
        assert session.select_round(2)
        assert session.selected_round_number == 2
        draft_pairings = session.pairings_view()
        assert draft_pairings.round_number == 2
        assert draft_pairings.round_status == "draft"
        assert "seeded_random v1" in draft_pairings.provenance
        assert "seed 42" in draft_pairings.provenance
        assert "wespa 0.1" in draft_pairings.provenance
        assert len(draft_pairings.boards) == 1
        assert draft_pairings.boards[0].outcome == "-"
        assert draft_pairings.boards[0].status == "draft"
        assert len(draft_pairings.standalone) == 1
        assert draft_pairings.standalone[0].kind == "bye"
        # The generated draft round matches the application query directly.
        engine_round = next(round_ for round_ in open_rounds if round_.number == 2)
        assert len(draft_pairings.boards) == len(engine_round.boards)
        assert len(draft_pairings.standalone) == len(engine_round.standalone_outcomes)

        # Round 1: completed game + bye from the application query.
        assert session.select_round(1)
        completed_pairings = session.pairings_view()
        assert completed_pairings.round_number == 1
        assert completed_pairings.round_status == "completed"
        assert completed_pairings.boards[0].outcome == "1 Alice 450 - 380 2 Bob"
        assert completed_pairings.boards[0].status == "recorded"
        engine_round_1 = open_rounds[0]
        assert engine_round_1.status is RoundStatus.COMPLETED

        results = session.results_view()
        assert results.message == ""
        assert [row.round_number for row in results.rows] == [1, 2, 3]
        assert [row.status for row in results.rows] == [
            "completed",
            "draft",
            "in_progress",
        ]
        assert results.rows[0].progress == "3/3 resolved"
        assert results.rows[0].results == ("Board 1: 1 Alice 450 - 380 2 Bob; 3 Cara bye (+100)")
        assert results.rows[1].progress == "-"
        # Draft rounds cannot contain board outcomes, but generated standalones
        # (odd-field byes) are already part of the draft plan.
        assert results.rows[1].results == "2 Bob bye (+100)"
        assert results.rows[2].progress == "1/3 resolved"
        assert results.rows[2].results == "1 Alice bye (+100)"

        standings = session.standings_view()
        assert standings.ruleset == "wespa 0.1"
        assert standings.message == ""
        assert len(standings.rows) == len(open_standings.rows)
        for displayed, engine_row in zip(standings.rows, open_standings.rows, strict=True):
            assert displayed.rank == engine_row.rank
            assert displayed.display_number == engine_row.display_number
            assert displayed.player_name == engine_row.player_name
            assert displayed.player_status == engine_row.player_status.value
            assert displayed.points == str(engine_row.points)
            assert displayed.wins == engine_row.wins
            assert displayed.draws == engine_row.draws
            assert displayed.losses == engine_row.losses
            assert displayed.byes == engine_row.byes
            assert displayed.forfeits == engine_row.forfeits
            assert displayed.games_played == engine_row.games_played
            assert displayed.spread == engine_row.spread
        assert [(row.rank, row.player_name, row.points, row.spread) for row in standings.rows] == [
            (1, "Alice", "2", 170),
            (2, "Cara", "1", 100),
            (3, "Bob", "0", -70),
        ]

        # Division navigation keeps the selected round when possible and clears it for zero rounds.
        assert session.next_division()
        assert session.selected_division_index == 1
        assert session.selected_division_name == "Intermediate"
        assert session.selected_round_number == 1
        intermediate_pairings = session.pairings_view()
        assert intermediate_pairings.round_number == 1
        assert intermediate_pairings.round_status == "draft"
        assert intermediate_pairings.boards == ()
        assert intermediate_pairings.standalone == ()
        assert intermediate_pairings.message == (
            "Draft round 1 has no boards or standalone outcomes yet."
        )
        assert [row.player_name for row in session.roster_view().rows] == ["Dan", "Eve"]

        assert session.next_division()
        assert session.selected_division_name == "Novice"
        novice_round = _selected_round(session)
        assert novice_round is None
        assert session.round_choices() == ()
        novice_pairings = session.pairings_view()
        assert novice_pairings.message == ("No rounds yet in division 'Novice' (planned 3).")
        novice_results = session.results_view()
        assert novice_results.rows == ()
        assert novice_results.message == "No rounds yet in division 'Novice'."
        assert session.next_division() is False
        assert session.next_round() is False
        assert session.previous_round() is False
        assert session.previous_division()
        assert session.previous_division()
        assert session.selected_division_name == "Open"
        assert not session.previous_division()
    finally:
        session.close()
    assert _is_open(session) is False


def test_session_header_and_empty_state_fixtures(tmp_path: Path) -> None:
    zero_path = tmp_path / "zero.db"
    create_zero_round_fixture(zero_path)
    session = TournamentSession()
    try:
        session.open_tournament(zero_path)
        header = session.header()
        assert header.status == "setup"
        assert header.division_name == "Solo"
        assert header.round_label == "No rounds yet (0/2 created)"
        assert session.round_choices() == ()
        assert session.pairings_view().message == ("No rounds yet in division 'Solo' (planned 2).")
        assert session.results_view().message == "No rounds yet in division 'Solo'."
        standings = session.standings_view()
        assert len(standings.rows) == 1
        assert standings.rows[0].player_name == "Solo Player"
        assert standings.rows[0].points == "0"
        assert session.previous_division() is False
        assert session.next_division() is False
    finally:
        session.close()

    no_div_path = tmp_path / "nodiv.db"
    create_no_division_fixture(no_div_path)
    session = TournamentSession()
    try:
        session.open_tournament(no_div_path)
        header = session.header()
        assert header.division_name == "No divisions"
        assert header.division_position == "-"
        assert header.round_label == "No division selected"
        assert session.division_choices() == ()
        assert session.selected_division_index is None
        assert session.roster_view().message == "No divisions in this tournament."
        assert session.pairings_view().message == "No divisions in this tournament."
        assert session.results_view().message == "No divisions in this tournament."
        assert session.standings_view().message == "No divisions in this tournament."
        assert session.next_division() is False
        assert session.previous_division() is False
    finally:
        session.close()

    unsupported_path = tmp_path / "unsupported.db"
    create_unsupported_ruleset_fixture(unsupported_path)
    session = TournamentSession()
    try:
        session.open_tournament(unsupported_path)
        standings = session.standings_view()
        assert standings.rows == ()
        assert standings.message.startswith("Standings unavailable:")
        assert "custom 9" in standings.message
    finally:
        session.close()


def test_session_open_refuses_missing_invalid_and_empty_files(tmp_path: Path) -> None:
    session = TournamentSession()
    with pytest.raises(SessionError, match="Enter a tournament file path"):
        session.open_tournament("   ")
    missing = tmp_path / "missing.db"
    with pytest.raises(SessionError, match="not found"):
        session.open_tournament(missing)
    assert not missing.exists()

    invalid = tmp_path / "invalid.db"
    invalid.write_text("not a tournament", encoding="utf-8")
    with pytest.raises(SessionError, match=r"file is not a database|not a Dornkirk"):
        session.open_tournament(invalid)
    assert invalid.read_text(encoding="utf-8") == "not a tournament"

    directory = tmp_path / "directory.db"
    directory.mkdir()
    with pytest.raises(SessionError, match="not a file"):
        session.open_tournament(directory)

    empty_tournament = tmp_path / "empty.db"
    with SqliteTournamentRepository.create_file(empty_tournament):
        pass
    with pytest.raises(SessionError, match="contains no tournament"):
        session.open_tournament(empty_tournament)
    assert not session.is_open
    assert session.path is None


def test_session_create_records_audit_and_cleans_up_failures(tmp_path: Path) -> None:
    session = TournamentSession()
    path = tmp_path / "created.db"
    try:
        session.create_tournament(
            path,
            name="Created Via Session",
            ruleset_identifier="wespa",
            ruleset_version="0.1",
            planned_rounds=4,
            default_bye_spread=75,
            default_forfeit_spread=-80,
            division_name="Open",
            players=(
                PlayerEntry("Alice", "W1", 1800, "USA"),
                PlayerEntry("Bob"),
            ),
        )
        assert session.is_open
        header = session.header()
        assert header.tournament_name == "Created Via Session"
        assert header.status == "setup"
        assert header.state_version == 4  # create + division + 2 players
        assert header.ruleset == "wespa 0.1"
        assert header.planned_rounds == 4
        assert header.round_label == "No rounds yet (0/4 created)"
        assert session.tournament.default_bye_spread == 75
        assert session.tournament.default_forfeit_spread == -80
        assert [row.player_name for row in session.roster_view().rows] == ["Alice", "Bob"]
    finally:
        session.close()

    with SqliteTournamentRepository.open(path) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        history = service.audit_history()
    assert tournament.name == "Created Via Session"
    assert tournament.status is TournamentStatus.SETUP
    assert [division.name for division in tournament.divisions] == ["Open"]
    assert [player.details.name for player in tournament.divisions[0].players] == [
        "Alice",
        "Bob",
    ]
    assert history[0].operation == "tournament.create"
    assert history[0].actor == Actor("tui-director", "Tournament Director")
    assert history[0].source is ChangeSource.HUMAN
    assert len(history) == tournament.state_version

    # Existing file refusal leaves bytes untouched.
    existing_before = path.read_bytes()
    with pytest.raises(SessionError, match="Refusing to overwrite existing tournament file"):
        session.create_tournament(path, name="Overwrite")
    assert path.read_bytes() == existing_before

    # Invalid/refused inputs do not create files.
    missing_parent = tmp_path / "missing-dir" / "new.db"
    with pytest.raises(SessionError, match="Parent directory does not exist"):
        session.create_tournament(missing_parent, name="New")
    assert not missing_parent.exists()

    invalid_name = tmp_path / "invalid-name.db"
    with pytest.raises(SessionError, match="Tournament name must not be empty"):
        session.create_tournament(invalid_name, name="  ")
    assert not invalid_name.exists()

    invalid_rounds = tmp_path / "invalid-rounds.db"
    with pytest.raises(SessionError, match="Planned rounds must be a positive integer"):
        session.create_tournament(invalid_rounds, name="New", planned_rounds=0)
    assert not invalid_rounds.exists()

    invalid_ruleset = tmp_path / "invalid-ruleset.db"
    with pytest.raises(SessionError, match="Invalid ruleset"):
        session.create_tournament(invalid_ruleset, name="New", ruleset_identifier=" ")
    assert not invalid_ruleset.exists()

    invalid_player = tmp_path / "invalid-player.db"
    with pytest.raises(SessionError, match="Invalid player entry"):
        session.create_tournament(
            invalid_player,
            name="New",
            players=(PlayerEntry("Alice", rating=-1),),
        )
    assert not invalid_player.exists()

    duplicate_wespa = tmp_path / "duplicate-wespa.db"
    with pytest.raises(SessionError, match="Could not create tournament file"):
        session.create_tournament(
            duplicate_wespa,
            name="Duplicate WESPA",
            players=(PlayerEntry("Alice", "W1"), PlayerEntry("Bob", "W1")),
        )
    assert not duplicate_wespa.exists()
    assert not Path(f"{duplicate_wespa}-journal").exists()
    assert _is_open(session) is False

    parsed = parse_player_lines("Alice | 1800 | USA | W1\n\n# comment\nBob\nCara | | GBR\n")
    assert parsed == (
        PlayerEntry("Alice", "W1", 1800, "USA"),
        PlayerEntry("Bob"),
        PlayerEntry("Cara", None, None, "GBR"),
    )
    with pytest.raises(ValueError, match="rating must be a non-negative integer"):
        parse_player_lines("Alice | -3")
    with pytest.raises(ValueError, match="at most four fields"):
        parse_player_lines("Alice | 1 | USA | W1 | extra")
    with pytest.raises(ValueError, match="player name must not be empty"):
        parse_player_lines(" | 1")


def test_session_browsing_and_refresh_do_not_mutate_and_refresh_sees_changes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)
    snapshot_before, audit_before = _read_state(path)
    session = TournamentSession(assistant=FakeAssistant())
    try:
        session.open_tournament(path, artifact_hint=tmp_path / "artifacts")
        assert session.assistant_available is True
        assert session.assistant_status == "Fake assistant ready (no provider calls)"
        assert session.header().artifact_hint == str(tmp_path / "artifacts")
        assert session.artifact_hint == tmp_path / "artifacts"

        for _ in range(2):
            session.roster_view()
            session.pairings_view()
            session.results_view()
            session.standings_view()
            session.select_round(1)
            session.next_round()
            session.previous_round()
            session.next_division()
            session.previous_division()
            result = session.refresh()
            assert result.changed is False
            assert result.version == snapshot_before.state_version
            assert result.previous_version == snapshot_before.state_version
            assert "no changes" in result.message
        snapshot_after, audit_after = _read_state(path)
        assert snapshot_after == snapshot_before
        assert audit_after == audit_before

        # External mutation is visible only after explicit refresh, with version updated.
        with SqliteTournamentRepository.open(path) as repository:
            service = TournamentService(repository)
            tournament = service.get_tournament()
            open_id = tournament.divisions[0].id
            modified = service.correct_game_result(
                open_id,
                1,
                1,
                460,
                380,
                context=RequestContext(
                    Actor("external-director", "External Director"),
                    ChangeSource.HUMAN,
                ),
            )
        assert modified.state_version == snapshot_before.state_version + 1
        result = session.refresh()
        assert result.changed is True
        assert result.version == modified.state_version
        assert session.header().state_version == modified.state_version
        session.select_round(1)
        assert session.pairings_view().boards[0].outcome == "1 Alice 460 - 380 2 Bob"
    finally:
        session.close()
    assert not session.is_open


def test_session_requires_open_tournament_for_views() -> None:
    session = TournamentSession()
    with pytest.raises(SessionError, match="No tournament is open"):
        session.header()
    with pytest.raises(SessionError, match="No tournament is open"):
        session.refresh()
    session.close()  # idempotent
