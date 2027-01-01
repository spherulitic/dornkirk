"""Textual pilot interaction tests for the E8.1 shell and structured views."""

from __future__ import annotations

import asyncio
from pathlib import Path

from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import DataTable, Input, Static, TextArea

from dornkirk.application import (
    Actor,
    AuditEntry,
    ChangeSource,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import Tournament, TournamentStatus
from dornkirk.simulation import run_simulation_to_artifacts
from dornkirk.simulation.scenario import load_scenario_toml
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import load_plan_toml
from dornkirk.tui import DisconnectedAssistant, TournamentSession
from dornkirk.tui.app import (
    CreatePane,
    DornkirkRootScreen,
    DornkirkTuiApp,
    HelpScreen,
    OpenPane,
    ShellPane,
)
from tests.tui.helpers import (
    create_main_fixture,
    create_no_division_fixture,
    create_unsupported_ruleset_fixture,
    create_zero_round_fixture,
    static_text,
    table_rows,
)


async def _press(pilot: Pilot[None], *keys: str) -> None:
    await pilot.press(*keys)
    await pilot.pause()


def _is_open(app: DornkirkTuiApp) -> bool:
    return app.session.is_open


def _is_visible(widget: Widget) -> bool:
    return bool(widget.display)


def _root(app: DornkirkTuiApp) -> DornkirkRootScreen:
    screen = app.screen
    assert isinstance(screen, DornkirkRootScreen)
    return screen


def _shell(app: DornkirkTuiApp) -> ShellPane:
    return _root(app).query_one(ShellPane)


def _open_pane(app: DornkirkTuiApp) -> OpenPane:
    return _root(app).query_one(OpenPane)


def _create_pane(app: DornkirkTuiApp) -> CreatePane:
    return _root(app).query_one(CreatePane)


def _text(app: DornkirkTuiApp, selector: str) -> str:
    return static_text(_root(app).query_one(selector, Static))


def _rows(app: DornkirkTuiApp) -> list[tuple[str, ...]]:
    return table_rows(_root(app).query_one("#data-table", DataTable))


def _read_state(path: Path) -> tuple[Tournament, tuple[AuditEntry, ...]]:
    with SqliteTournamentRepository.open(path) as repository:
        service = TournamentService(repository)
        return service.get_tournament(), service.audit_history()


def test_app_opens_existing_and_keyboard_navigates_all_views(tmp_path: Path) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)
    state_before, audit_before = _read_state(path)

    # Application query results used as the source of truth for displayed values.
    with SqliteTournamentRepository.open(path) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        open_division = tournament.divisions[0]
        open_rounds = service.get_division_rounds(open_division.id)
        open_standings = service.get_division_standings(open_division.id)
        intermediate_division = tournament.divisions[1]
        intermediate_standings = service.get_division_standings(intermediate_division.id)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            root = _root(app)
            shell = _shell(app)
            assert shell.display is True
            assert _open_pane(app).display is False
            assert _create_pane(app).display is False
            assert app.session.is_open

            context = _text(app, "#context-bar")
            assert "TUI Invitational" in context
            assert "status: in_progress" in context
            assert f"version: {tournament.state_version}" in context
            assert "ruleset: wespa 0.1" in context
            assert "Division: Open (1/3)" in context
            assert "Round 3/3 (in_progress)" in context
            assert "Artifacts hint:" not in context
            assert "No divisions" not in _text(app, "#division-list")
            assert "Open" in _text(app, "#division-list")
            assert "Intermediate" in _text(app, "#division-list")
            assert "Novice" in _text(app, "#division-list")
            assistant = _text(app, "#assistant-pane")
            assert "disconnected" in assistant
            assert root.query_one("#assistant-input", Input).disabled is True

            # Roster matches the application tournament snapshot for Open.
            assert _text(app, "#view-title") == "Roster"
            roster_rows = _rows(app)
            assert roster_rows == [
                ("1", "Alice", "Rating 1800 · USA · WESPA W1", "active", "-"),
                ("2", "Bob", "Rating 1700 · RSA · WESPA W2", "active", "-"),
                ("3", "Cara", "Rating 1600 · GBR · WESPA W3", "active", "-"),
            ]
            assert [row[1] for row in roster_rows] == [
                player.details.name for player in open_division.players
            ]
            assert [row[0] for row in roster_rows] == [
                str(player.display_number) for player in open_division.players
            ]
            assert [row[3] for row in roster_rows] == [
                player.status.value for player in open_division.players
            ]

            # Pairings: default round 3 in progress with standalone bye.
            await _press(pilot, "2")
            assert _text(app, "#view-title") == "Pairings"
            assert "Round 3 (in_progress)" in _text(app, "#view-subtitle")
            assert _rows(app) == [("1", "2 Bob", "3 Cara", "2 Bob", "-", "unresolved")]
            assert "bye: 1 Alice (spread +100)" in _text(app, "#standalone-panel")
            assert "Pairing provenance: none" in _text(app, "#provenance-line")
            engine_round_3 = open_rounds[2]
            assert engine_round_3.status.value == "in_progress"
            assert _rows(app)[0][0] == str(engine_round_3.boards[0].number)

            # Previous to round 2 draft (provenance, strategy, seed, bye).
            await _press(pilot, "p")
            assert "Round 2 (draft)" in _text(app, "#view-subtitle")
            round_2_rows = _rows(app)
            assert round_2_rows[0][0] == "1"
            assert round_2_rows[0][4] == "-"
            assert round_2_rows[0][5] == "draft"
            provenance = _text(app, "#provenance-line")
            assert "seeded_random v1" in provenance
            assert "seed 42" in provenance
            assert "wespa 0.1" in provenance
            assert "Standalone outcomes:" in _text(app, "#standalone-panel")
            assert "bye:" in _text(app, "#standalone-panel")
            assert "spread +100" in _text(app, "#standalone-panel")

            # Previous to completed round 1 with game + bye.
            await _press(pilot, "p")
            assert "Round 1 (completed)" in _text(app, "#view-subtitle")
            round_1_rows = _rows(app)
            assert round_1_rows == [
                (
                    "1",
                    "1 Alice",
                    "2 Bob",
                    "1 Alice",
                    "1 Alice 450 - 380 2 Bob",
                    "recorded",
                )
            ]
            assert "bye: 3 Cara (spread +100)" in _text(app, "#standalone-panel")
            engine_round_1 = open_rounds[0]
            assert engine_round_1.status.value == "completed"
            assert engine_round_1.boards[0].outcome is not None

            # Round navigation boundaries.
            await _press(pilot, "n")
            assert app.session.selected_round_number == 2
            await _press(pilot, "n")
            assert app.session.selected_round_number == 3
            await _press(pilot, "n")
            assert app.session.selected_round_number == 3
            assert "Already at last round" in _text(app, "#status-area")
            await _press(pilot, "p")
            await _press(pilot, "p")
            await _press(pilot, "p")
            assert app.session.selected_round_number == 1
            assert "Already at first round" in _text(app, "#status-area")

            # Results view shows all round statuses/results directly from rounds.
            await _press(pilot, "3")
            assert _text(app, "#view-title") == "Results"
            results_rows = _rows(app)
            assert results_rows == [
                (
                    "1",
                    "completed",
                    "3/3 resolved",
                    "Board 1: 1 Alice 450 - 380 2 Bob; 3 Cara bye (+100)",
                ),
                ("2", "draft", "-", "2 Bob bye (+100)"),
                ("3", "in_progress", "1/3 resolved", "1 Alice bye (+100)"),
            ]
            assert [row[1] for row in results_rows] == [
                round_.status.value for round_ in open_rounds
            ]

            # Standings table matches the application/rules standings query.
            await _press(pilot, "4")
            assert _text(app, "#view-title") == "Standings"
            standings_rows = _rows(app)
            expected_standings = [
                (
                    str(row.rank),
                    str(row.display_number),
                    row.player_name,
                    row.player_status.value,
                    str(row.points),
                    str(row.wins),
                    str(row.draws),
                    str(row.losses),
                    str(row.byes),
                    str(row.forfeits),
                    str(row.games_played),
                    str(row.spread),
                )
                for row in open_standings.rows
            ]
            assert standings_rows == expected_standings
            assert standings_rows[0][:5] == ("1", "1", "Alice", "active", "2")
            assert standings_rows[1][:5] == ("2", "3", "Cara", "active", "1")
            assert standings_rows[2][:5] == ("3", "2", "Bob", "active", "0")

            # Division navigation to Intermediate empty draft.
            await _press(pilot, "]")
            assert "Division: Intermediate (2/3)" in _text(app, "#context-bar")
            intermediate_rows = _rows(app)
            expected_intermediate = [
                (
                    str(row.rank),
                    str(row.display_number),
                    row.player_name,
                    row.player_status.value,
                    str(row.points),
                    str(row.wins),
                    str(row.draws),
                    str(row.losses),
                    str(row.byes),
                    str(row.forfeits),
                    str(row.games_played),
                    str(row.spread),
                )
                for row in intermediate_standings.rows
            ]
            assert intermediate_rows == expected_intermediate
            assert [row[2] for row in intermediate_rows] == ["Dan", "Eve"]

            await _press(pilot, "2")
            assert "Round 1 (draft)" in _text(app, "#view-subtitle")
            assert _text(app, "#view-empty") == (
                "Draft round 1 has no boards or standalone outcomes yet."
            )
            assert _root(app).query_one("#data-table", DataTable).display is False
            assert _text(app, "#standalone-panel") == "Standalone outcomes: none"

            await _press(pilot, "1")
            assert [row[1] for row in _rows(app)] == ["Dan", "Eve"]

            # Division navigation to Novice zero-round state.
            await _press(pilot, "]")
            assert "Division: Novice (3/3)" in _text(app, "#context-bar")
            assert "No rounds yet (0/3 created)" in _text(app, "#context-bar")
            await _press(pilot, "2")
            assert _text(app, "#view-empty") == ("No rounds yet in division 'Novice' (planned 3).")
            await _press(pilot, "p")
            assert "No rounds available in this division." in _text(app, "#status-area")
            await _press(pilot, "n")
            assert "No rounds available in this division." in _text(app, "#status-area")
            await _press(pilot, "3")
            assert _text(app, "#view-empty") == ("No rounds yet in division 'Novice'.")
            await _press(pilot, "1")
            assert _rows(app) == [("1", "Frank", "Rating 1200", "active", "-")]
            await _press(pilot, "]")
            assert "Already at last division." in _text(app, "#status-area")

            # Back to Open, standings; cursor/focus survives refresh.
            await _press(pilot, "[")
            await _press(pilot, "[")
            assert "Division: Open (1/3)" in _text(app, "#context-bar")
            await _press(pilot, "4")
            table = _root(app).query_one("#data-table", DataTable)
            assert table.has_focus
            await _press(pilot, "down")
            assert table.cursor_row == 1
            await _press(pilot, "r")
            assert "Refreshed to v" in _text(app, "#status-area")
            assert "no changes" in _text(app, "#status-area")
            assert table.has_focus
            assert table.cursor_row == 1

            # Help overlay opens and closes with keyboard, preserving view.
            await _press(pilot, "?")
            assert isinstance(app.screen, HelpScreen)
            help_text = static_text(app.screen.query_one("#help-text", Static))
            assert "1        Roster" in help_text
            assert "[ / ]" in help_text
            assert "Ctrl+S" in help_text
            await _press(pilot, "escape")
            assert isinstance(app.screen, DornkirkRootScreen)
            assert _text(app, "#view-title") == "Standings"
            assert app.session.tournament.state_version == tournament.state_version

        assert not app.session.is_open

    asyncio.run(scenario())
    state_after, audit_after = _read_state(path)
    assert state_after == state_before
    assert audit_after == audit_before


def test_app_refresh_after_external_mutation_updates_context_and_views(
    tmp_path: Path,
) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            initial_version = app.session.tournament.state_version
            await _press(pilot, "2")
            await _press(pilot, "p")
            await _press(pilot, "p")
            assert "1 Alice 450 - 380 2 Bob" in _rows(app)[0][4]

            # Simulate an external application client changing state while open.
            with SqliteTournamentRepository.open(path) as repository:
                service = TournamentService(repository)
                open_id = service.get_tournament().divisions[0].id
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
            assert modified.state_version == initial_version + 1

            await _press(pilot, "r")
            context = _text(app, "#context-bar")
            assert f"version: {modified.state_version}" in context
            assert "state updated" in _text(app, "#status-area")
            assert "1 Alice 460 - 380 2 Bob" in _rows(app)[0][4]

    asyncio.run(scenario())


def test_app_launcher_open_errors_and_open_existing(tmp_path: Path) -> None:
    fixture = tmp_path / "existing.db"
    create_main_fixture(fixture)
    invalid = tmp_path / "invalid.db"
    invalid.write_text("not a tournament", encoding="utf-8")
    missing = tmp_path / "missing.db"

    async def scenario() -> None:
        app = DornkirkTuiApp()
        async with app.run_test() as pilot:
            await pilot.pause()
            assert _open_pane(app).display is True
            assert _shell(app).display is False
            assert app.session.is_open is False
            path_input = _root(app).query_one("#path-input", Input)
            message = _root(app).query_one("#open-message", Static)

            path_input.value = str(missing)
            await _press(pilot, "enter")
            assert "Tournament file not found" in static_text(message)
            assert _open_pane(app).display is True
            assert not missing.exists()
            assert app.session.is_open is False

            path_input.value = str(invalid)
            await _press(pilot, "enter")
            assert static_text(message)
            assert "file is not a database" in static_text(
                message
            ) or "not a Dornkirk tournament database" in static_text(message)
            assert invalid.read_text(encoding="utf-8") == "not a tournament"

            path_input.value = str(tmp_path)
            await _press(pilot, "enter")
            assert "not a file" in static_text(message)

            path_input.value = str(fixture)
            await _press(pilot, "enter")
            assert _shell(app).display is True
            assert _open_pane(app).display is False
            assert "TUI Invitational" in _text(app, "#context-bar")

    asyncio.run(scenario())


def test_app_open_pane_switches_to_create_form_and_back(tmp_path: Path) -> None:
    initial = tmp_path / "prefilled.db"

    async def scenario() -> None:
        app = DornkirkTuiApp()
        async with app.run_test() as pilot:
            await pilot.pause()
            path_input = _root(app).query_one("#path-input", Input)
            path_input.value = str(initial)
            await _press(pilot, "ctrl+n")
            assert _create_pane(app).display is True
            assert _open_pane(app).display is False
            create_path = _root(app).query_one("#create-path", Input)
            assert create_path.value == str(initial)
            create_name = _root(app).query_one("#create-name", Input)
            create_name.value = "Unsaved Draft"
            await _press(pilot, "escape")
            assert _open_pane(app).display is True
            assert _create_pane(app).display is False
            assert _root(app).query_one("#path-input", Input).value == str(initial)
            assert not initial.exists()

    asyncio.run(scenario())


def test_app_create_flow_validates_refuses_and_creates_real_database(
    tmp_path: Path,
) -> None:
    existing = tmp_path / "existing.db"
    create_main_fixture(existing)
    existing_bytes = existing.read_bytes()
    target = tmp_path / "new.db"

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=target, create_new=True)
        async with app.run_test() as pilot:
            await pilot.pause()
            pane = _create_pane(app)
            assert pane.display is True
            assert _shell(app).display is False
            path_input = _root(app).query_one("#create-path", Input)
            name_input = _root(app).query_one("#create-name", Input)
            rounds_input = _root(app).query_one("#create-planned-rounds", Input)
            players_input = _root(app).query_one("#create-players", TextArea)
            message = _root(app).query_one("#create-message", Static)
            assert path_input.value == str(target)
            assert _root(app).query_one("#create-ruleset-id", Input).value == "wespa"
            assert _root(app).query_one("#create-ruleset-version", Input).value == "0.1"
            assert _root(app).query_one("#create-division", Input).value == "Open"

            # Invalid name: clear message, no file.
            name_input.value = "  "
            await _press(pilot, "ctrl+s")
            assert "Tournament name must not be empty" in static_text(message)
            assert not target.exists()
            assert pane.display is True

            # Invalid integer: clear message, no file.
            name_input.value = "TUI Created"
            rounds_input.value = "not-a-number"
            await _press(pilot, "ctrl+s")
            assert "Planned rounds must be an integer" in static_text(message)
            assert not target.exists()

            # Invalid player line: clear message, no file.
            rounds_input.value = "3"
            players_input.text = "Alice | -5"
            await _press(pilot, "ctrl+s")
            assert "rating must be a non-negative integer" in static_text(message)
            assert not target.exists()

            # Existing file refusal: unchanged file bytes.
            path_input.value = str(existing)
            players_input.text = "Alice"
            await _press(pilot, "ctrl+s")
            assert "Refusing to overwrite existing tournament file" in static_text(message)
            assert existing.read_bytes() == existing_bytes
            assert pane.display is True
            assert app.session.is_open is False

            # Missing parent directory: clear message, no file.
            missing_parent = tmp_path / "missing" / "new.db"
            path_input.value = str(missing_parent)
            await _press(pilot, "ctrl+s")
            assert "Parent directory does not exist" in static_text(message)
            assert not missing_parent.exists()

            # Application failure after file creation cleans up the new file.
            duplicate = tmp_path / "duplicate.db"
            path_input.value = str(duplicate)
            players_input.text = "Alice | | | W1\nBob | | | W1"
            await _press(pilot, "ctrl+s")
            assert "Could not create tournament file" in static_text(message)
            assert "WESPA id" in static_text(message)
            assert not duplicate.exists()
            assert not Path(f"{duplicate}-journal").exists()
            assert pane.display is True
            assert app.session.is_open is False

            # Valid create transitions to shell with roster/header data.
            players_input.text = "Alice | 1800 | USA | W1\nBob | 1700\nCara\n"
            path_input.value = str(target)
            await _press(pilot, "ctrl+s")
            assert _is_visible(_shell(app)) is True
            assert _is_visible(pane) is False
            context = _text(app, "#context-bar")
            assert "TUI Created" in context
            assert "status: setup" in context
            assert "version: 5" in context  # create + division + 3 players
            assert "ruleset: wespa 0.1" in context
            assert "Division: Open (1/1)" in context
            assert "No rounds yet (0/3 created)" in context
            assert _rows(app) == [
                ("1", "Alice", "Rating 1800 · USA · WESPA W1", "active", "-"),
                ("2", "Bob", "Rating 1700", "active", "-"),
                ("3", "Cara", "-", "active", "-"),
            ]
            assert _text(app, "#view-title") == "Roster"
            assert "disconnected" in _text(app, "#assistant-pane")
            await _press(pilot, "2")
            assert _text(app, "#view-empty") == ("No rounds yet in division 'Open' (planned 3).")

    asyncio.run(scenario())
    assert target.exists()
    assert existing.read_bytes() == existing_bytes
    with SqliteTournamentRepository.open(target) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        history = service.audit_history()
    assert tournament.name == "TUI Created"
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.planned_rounds == 3
    assert tournament.ruleset.identifier == "wespa"
    assert tournament.ruleset.version == "0.1"
    assert [division.name for division in tournament.divisions] == ["Open"]
    assert [player.details.name for player in tournament.divisions[0].players] == [
        "Alice",
        "Bob",
        "Cara",
    ]
    assert [player.details.rating for player in tournament.divisions[0].players] == [
        1800,
        1700,
        None,
    ]
    assert history[0].operation == "tournament.create"
    assert history[0].actor == Actor("tui-director", "Tournament Director")
    assert history[0].source is ChangeSource.HUMAN
    assert len(history) == tournament.state_version


def test_app_edge_state_fixtures_and_unsupported_ruleset(tmp_path: Path) -> None:
    zero_path = tmp_path / "zero.db"
    create_zero_round_fixture(zero_path)
    no_div_path = tmp_path / "nodiv.db"
    create_no_division_fixture(no_div_path)
    unsupported_path = tmp_path / "unsupported.db"
    create_unsupported_ruleset_fixture(unsupported_path)

    async def scenario() -> None:
        zero_app = DornkirkTuiApp(startup_path=zero_path)
        async with zero_app.run_test() as pilot:
            await pilot.pause()
            context = _text(zero_app, "#context-bar")
            assert "Zero Round Setup" in context
            assert "status: setup" in context
            assert "Division: Solo (1/1)" in context
            assert "No rounds yet (0/2 created)" in context
            await _press(pilot, "2")
            assert _text(zero_app, "#view-empty") == (
                "No rounds yet in division 'Solo' (planned 2)."
            )
            await _press(pilot, "3")
            assert _text(zero_app, "#view-empty") == ("No rounds yet in division 'Solo'.")
            await _press(pilot, "4")
            assert _rows(zero_app) == [
                ("1", "1", "Solo Player", "active", "0", "0", "0", "0", "0", "0", "0", "0")
            ]

        no_div_app = DornkirkTuiApp(startup_path=no_div_path)
        async with no_div_app.run_test() as pilot:
            await pilot.pause()
            context = _text(no_div_app, "#context-bar")
            assert "No Divisions Yet" in context
            assert "Division: No divisions (-)" in context
            assert "No division selected" in context
            assert _text(no_div_app, "#division-list") == "No divisions."
            assert _text(no_div_app, "#view-empty") == ("No divisions in this tournament.")
            await _press(pilot, "]")
            assert "No divisions in this tournament." in _text(no_div_app, "#status-area")
            await _press(pilot, "2")
            assert _text(no_div_app, "#view-empty") == ("No divisions in this tournament.")
            await _press(pilot, "4")
            assert _text(no_div_app, "#view-empty") == ("No divisions in this tournament.")

        unsupported_app = DornkirkTuiApp(startup_path=unsupported_path)
        async with unsupported_app.run_test() as pilot:
            await pilot.pause()
            await _press(pilot, "4")
            empty = _text(unsupported_app, "#view-empty")
            assert empty.startswith("Standings unavailable:")
            assert "custom 9" in empty
            await _press(pilot, "1")
            assert _rows(unsupported_app)[0][1] == "Alice"

    asyncio.run(scenario())


def test_app_opens_simulation_artifact_database_and_optional_artifact_hint(
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    plan = load_plan_toml(repo_root / "examples" / "lab_plan.toml")
    scenario_config = load_scenario_toml(repo_root / "examples" / "lab_scenario.toml")
    artifacts = run_simulation_to_artifacts(plan, scenario_config, tmp_path / "run")
    database_path = artifacts.database_path
    assert database_path is not None
    assert database_path.name == "tournament.db"

    async def scenario() -> None:
        with_hint = DornkirkTuiApp(
            startup_path=database_path,
            artifact_hint=artifacts.output_directory,
        )
        async with with_hint.run_test() as pilot:
            await pilot.pause()
            context = _text(with_hint, "#context-bar")
            assert "Dornkirk Example Lab" in context
            assert "status: completed" in context
            assert "Artifacts:" in context
            assert str(artifacts.output_directory) in context
            assert "press b to open externally" in context
            await _press(pilot, "4")
            assert _rows(with_hint)
            await _press(pilot, "]")
            assert "Division: Division 2 (2/2)" in _text(with_hint, "#context-bar")
            await _press(pilot, "2")
            assert _rows(with_hint)

        without_hint = DornkirkTuiApp(startup_path=database_path)
        async with without_hint.run_test() as pilot:
            await pilot.pause()
            assert "Artifacts: not configured" in _text(without_hint, "#context-bar")

    asyncio.run(scenario())


def test_app_works_with_placeholder_and_injected_assistant_gateway(
    tmp_path: Path,
) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)

    class FakeGateway:
        @property
        def available(self) -> bool:
            return True

        @property
        def status_text(self) -> str:
            return "Fake assistant ready (no calls)"

    async def scenario() -> None:
        session = TournamentSession(assistant=FakeGateway())
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.session is session
            assert "Fake assistant ready (no calls)" in _text(app, "#assistant-pane")
            await _press(pilot, "2")
            assert _rows(app)
            await _press(pilot, "3")
            assert _rows(app)
            await _press(pilot, "4")
            assert _rows(app)
            assert app.session.assistant_available is True

        absent_app = DornkirkTuiApp(startup_path=path)
        async with absent_app.run_test() as pilot:
            await pilot.pause()
            assert isinstance(absent_app.session.assistant, DisconnectedAssistant)
            assert "disconnected" in _text(absent_app, "#assistant-pane")
            await _press(pilot, "2")
            assert _rows(absent_app)

    asyncio.run(scenario())


def test_app_open_other_closes_repository_and_returns_to_launcher(
    tmp_path: Path,
) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.session.is_open
            await _press(pilot, "o")
            assert _is_open(app) is False
            assert _is_visible(_open_pane(app)) is True
            assert _is_visible(_shell(app)) is False
            assert "Closed current tournament" in _text(app, "#open-message")
            assert _root(app).query_one("#path-input", Input).value == str(path)
            # Reopen the same file cleanly from the launcher.
            await _press(pilot, "enter")
            assert _shell(app).display is True
            assert app.session.is_open
            assert "TUI Invitational" in _text(app, "#context-bar")
        assert not app.session.is_open

    asyncio.run(scenario())
