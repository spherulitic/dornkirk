from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from textual.widgets import Input, Static, TextArea

from dornkirk.application import Actor, ChangeSource, RequestContext
from dornkirk.domain import (
    TournamentNotReadyError,
    WespaValidationStatus,
)
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tui import PlayerEntry, TournamentSession
from dornkirk.tui.app import (
    CandidateSelectionScreen,
    DornkirkRootScreen,
    DornkirkTuiApp,
)
from dornkirk.wespa import WespaApiError, WespaPlayerRecord
from tests.support import FakePlayerDirectory
from tests.tui.helpers import static_text

RETRIEVED = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _FixedClock:
    def now(self) -> datetime:
        return RETRIEVED


def _record(player_id: str, name: str, rating: int) -> WespaPlayerRecord:
    return WespaPlayerRecord(
        player_id,
        name,
        "USA",
        rating,
        f"https://wespa-api.example/v2/player/{player_id}",
    )


HUMAN = RequestContext(Actor("director", "Director"), ChangeSource.HUMAN)


def test_bulk_create_imports_unique_wespa_matches_and_marks_unresolved_unverified(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bulk.db"
    directory = FakePlayerDirectory(
        (
            _record("3039", "Alice Canonical", 1777),
            _record("4040", "Cara Canonical", 1600),
        )
    )
    session = TournamentSession(
        wespa_directory=directory,
        clock=_FixedClock(),
    )
    session.create_tournament(
        path,
        name="Bulk Cup",
        planned_rounds=1,
        players=(
            PlayerEntry("alice canonical", rating=1000, country="CAN"),
            PlayerEntry("Bob Local", rating=1400),
            PlayerEntry("Local Alias", wespa_id="4040", rating=1200),
        ),
    )
    tournament = session.tournament
    players = sorted(tournament.divisions[0].players, key=lambda player: player.display_number)
    assert [player.details.name for player in players] == [
        "Alice Canonical",
        "Bob Local",
        "Cara Canonical",
    ]
    assert [player.details.wespa_validation.status for player in players] == [
        WespaValidationStatus.VERIFIED,
        WespaValidationStatus.UNVERIFIED,
        WespaValidationStatus.VERIFIED,
    ]
    assert players[0].details.rating == 1777
    assert players[0].details.country == "USA"
    assert players[1].details.rating == 1400
    assert players[2].details.wespa_id == "4040"
    assert directory.search_calls == ["alice canonical", "Bob Local"]
    assert directory.lookup_calls == ["3039", "4040"]
    assert "2 WESPA-verified" in session.status_note
    assert "1 unverified" in session.status_note
    assert "Bob Local" in session.status_note

    with pytest.raises(TournamentNotReadyError) as error:
        session.service.start_tournament(context=HUMAN)
    assert "Bob Local" in str(error.value)
    session.close()


def test_bulk_create_during_outage_adds_unverified_and_stops_after_first_failure(
    tmp_path: Path,
) -> None:
    path = tmp_path / "outage.db"
    directory = FakePlayerDirectory()
    directory.search_error = WespaApiError("WESPA API request failed: offline", url="https://x")
    session = TournamentSession(
        wespa_directory=directory,
        clock=_FixedClock(),
    )
    session.create_tournament(
        path,
        name="Outage Cup",
        planned_rounds=1,
        players=(
            PlayerEntry("Alice"),
            PlayerEntry("Bob"),
            PlayerEntry("Cara"),
        ),
    )
    players = sorted(
        session.tournament.divisions[0].players,
        key=lambda player: player.display_number,
    )
    assert [player.details.name for player in players] == ["Alice", "Bob", "Cara"]
    assert all(
        player.details.wespa_validation.status is WespaValidationStatus.UNVERIFIED
        for player in players
    )
    assert len(directory.search_calls) == 1
    assert "3 unverified" in session.status_note
    assert "Alice, Bob, Cara" in session.status_note
    session.close()


def test_bulk_create_with_all_verified_players_reports_ready_roster(tmp_path: Path) -> None:
    path = tmp_path / "verified.db"
    directory = FakePlayerDirectory((_record("1", "Alice", 1800),))
    session = TournamentSession(wespa_directory=directory, clock=_FixedClock())
    session.create_tournament(
        path,
        name="Verified Cup",
        planned_rounds=1,
        players=(PlayerEntry("Alice"),),
    )
    assert session.tournament.divisions[0].players[0].details.wespa_validation.status is (
        WespaValidationStatus.VERIFIED
    )
    assert "all 1 players WESPA-verified" in session.status_note
    session.close()


def test_tui_assistant_gateway_adds_verified_player_without_pending_review(
    tmp_path: Path,
) -> None:
    from dornkirk.application import TournamentService
    from dornkirk.assistant import (
        AssistantTurn,
        FinishReason,
        ScriptedProvider,
        ToolCall,
    )
    from dornkirk.domain import RulesetRef
    from dornkirk.tui.assistant import AssistantSessionGateway

    path = tmp_path / "assistant.db"
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        service.create_tournament(
            name="Assistant TUI",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=1,
            context=HUMAN,
        )
        tournament = service.add_division("Open", context=HUMAN)
        division_id = tournament.divisions[0].id

    directory = FakePlayerDirectory((_record("3039", "Alice Example", 1777),))
    provider = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    ToolCall(
                        "add-alice",
                        "add_player_with_wespa",
                        f'{{"division_id":"{division_id}","name":"Alice Example"}}',
                    ),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Alice was added and verified.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    gateway = AssistantSessionGateway(
        provider=provider,
        wespa_directory=directory,
        clock=_FixedClock(),
    )
    session = TournamentSession(
        assistant=gateway,
        wespa_directory=directory,
        clock=_FixedClock(),
    )
    session.open_tournament(path)
    turn = session.send_conversation_message("Add Alice Example to Open.")

    assert turn.ok
    assert turn.pending_proposals == ()
    player = session.tournament.divisions[0].players[0]
    assert player.details.name == "Alice Example"
    assert player.details.wespa_id == "3039"
    assert player.details.wespa_validation.status is WespaValidationStatus.VERIFIED
    session.close()


def test_tui_create_candidate_chooser_resolves_ambiguous_partial_match(tmp_path: Path) -> None:
    path = tmp_path / "chooser.db"
    directory = FakePlayerDirectory(
        (
            _record("1", "Bob Example", 1800),
            _record("2", "Bobby Tables", 1700),
        )
    )
    session = TournamentSession(wespa_directory=directory, clock=_FixedClock())

    async def scenario() -> None:
        app = DornkirkTuiApp(session=session, startup_path=path, create_new=True)
        async with app.run_test() as pilot:
            await pilot.pause()
            root = next(
                screen
                for screen in reversed(app.screen_stack)
                if isinstance(screen, DornkirkRootScreen)
            )
            root.query_one("#create-name", Input).value = "Chooser Cup"
            root.query_one("#create-players", TextArea).text = "Bob"
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert isinstance(app.screen, CandidateSelectionScreen)
            title = static_text(app.screen.query_one("#candidate-title", Static))
            assert "Multiple WESPA matches for 'Bob'" in title
            list_text = (
                static_text(app.screen.query_one("#candidate-list", Static)) if False else ""
            )
            del list_text
            # Move from the first candidate to the second, then select with Enter.
            await pilot.press("down", "enter")
            await pilot.pause()
            assert session.is_open
            player = session.tournament.divisions[0].players[0]
            assert player.details.name == "Bobby Tables"
            assert player.details.wespa_id == "2"
            assert player.details.wespa_validation.status is WespaValidationStatus.VERIFIED

    asyncio.run(scenario())


def test_tui_create_candidate_chooser_can_leave_player_unverified(tmp_path: Path) -> None:
    path = tmp_path / "leave-unverified.db"
    directory = FakePlayerDirectory(
        (
            _record("1", "Bob Example", 1800),
            _record("2", "Bobby Tables", 1700),
        )
    )
    session = TournamentSession(wespa_directory=directory, clock=_FixedClock())

    async def scenario() -> None:
        app = DornkirkTuiApp(session=session, startup_path=path, create_new=True)
        async with app.run_test() as pilot:
            await pilot.pause()
            root = next(
                screen
                for screen in reversed(app.screen_stack)
                if isinstance(screen, DornkirkRootScreen)
            )
            root.query_one("#create-name", Input).value = "Manual Cup"
            root.query_one("#create-players", TextArea).text = "Bob | 1500 | CAN"
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert isinstance(app.screen, CandidateSelectionScreen)
            await pilot.click("#candidate-leave-button")
            await pilot.pause()
            assert session.is_open
            player = session.tournament.divisions[0].players[0]
            assert player.details.name == "Bob"
            assert player.details.wespa_id is None
            assert player.details.rating == 1500
            assert player.details.country == "CAN"
            assert player.details.wespa_validation.status is WespaValidationStatus.UNVERIFIED

    asyncio.run(scenario())


def test_tui_assistant_add_player_updates_hud_to_roster(tmp_path: Path) -> None:
    from textual.widgets import DataTable

    from dornkirk.application import TournamentService
    from dornkirk.assistant import (
        AssistantTurn,
        FinishReason,
        ScriptedProvider,
        ToolCall,
    )
    from dornkirk.domain import RulesetRef
    from dornkirk.tui.app import DornkirkTuiApp
    from dornkirk.tui.assistant import AssistantSessionGateway
    from tests.tui.helpers import table_rows

    path = tmp_path / "hud-add.db"
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        service.create_tournament(
            name="HUD Add",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=1,
            context=HUMAN,
        )
        tournament = service.add_division("Open", context=HUMAN)
        division_id = tournament.divisions[0].id

    directory = FakePlayerDirectory((_record("3039", "Alice Example", 1777),))
    provider = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    ToolCall(
                        "add-alice",
                        "add_player_with_wespa",
                        f'{{"division_id":"{division_id}","name":"Alice Example"}}',
                    ),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Alice was added and verified.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    gateway = AssistantSessionGateway(
        provider=provider,
        wespa_directory=directory,
        clock=_FixedClock(),
    )
    session = TournamentSession(
        assistant=gateway,
        wespa_directory=directory,
        clock=_FixedClock(),
    )

    async def scenario() -> None:
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            root = next(
                screen
                for screen in reversed(app.screen_stack)
                if isinstance(screen, DornkirkRootScreen)
            )
            # Start on a different HUD view so the assistant action must switch it.
            await pilot.press("escape")
            await pilot.press("2")
            await pilot.pause()
            assert static_text(root.query_one("#view-title", Static)) == "Pairings"
            await pilot.press("c")
            input_widget = root.query_one("#assistant-input", Input)
            assert app.focused is input_widget
            input_widget.value = "Add Alice Example to Open."
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert static_text(root.query_one("#view-title", Static)) == "Roster"
            rows = table_rows(root.query_one("#data-table", DataTable))
            assert any("Alice Example" in row[1] for row in rows)
            assert app.focused is input_widget

    asyncio.run(scenario())
    session.close()
