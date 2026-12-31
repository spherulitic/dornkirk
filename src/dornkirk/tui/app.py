"""Textual shell and structured tournament views for E8.1.

All panes and widgets talk only to :class:`dornkirk.tui.session.TournamentSession`;
they never open SQLite, run SQL, or call assistant/provider SDKs. Textual is an
optional dependency imported only by this module and the package entry point.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widget import Widget
from textual.widgets import Button, DataTable, Footer, Header, Input, Static, TextArea

from dornkirk.tui.session import (
    VIEW_NAMES,
    DisconnectedAssistant,
    PlayerEntry,
    SessionError,
    TournamentSession,
    parse_player_lines,
)

type BindingEntry = Binding | tuple[str, str] | tuple[str, str, str]

HELP_TEXT = """\
Structured views
  1        Roster
  2        Pairings
  3        Results
  4        Standings

Navigation
  [ / ]    Previous / next division
  p / n    Previous / next round
  r        Refresh from the current service snapshot
  ? or h   This help
  o        Close this tournament and open/create another
  q        Quit

Create/open notes
  Open an existing tournament .db path from the launcher (any valid
  tournament database, including simulation runner output).
  Create a new tournament with name, ruleset, planned rounds, spreads,
  division, and optional player lines:
      Name | rating | country | wespa_id
  In the create form use Ctrl+S to submit and Escape to go back.
  Escape or ? closes this help.

Assistant
  The conversation pane is a disconnected placeholder in E8.1.
  Structured browsing and refreshing work without an assistant/provider;
  E8.2/E8.3 will connect score entry, proposals, and conversation.
"""


def _parse_int(raw: str, label: str) -> int:
    text = raw.strip()
    if not text:
        raise ValueError(f"{label} is required.")
    try:
        return int(text)
    except ValueError:
        raise ValueError(f"{label} must be an integer.") from None


def _tui_app(widget: Widget) -> DornkirkTuiApp:
    app = widget.app
    assert isinstance(app, DornkirkTuiApp)
    return app


class DornkirkTuiApp(App[None]):
    """Keyboard-first Textual app for opening/creating and browsing tournaments."""

    CSS = """
    #context-bar { height: auto; padding: 0 1; background: $boost; }
    #shell-pane { height: 1fr; }
    #shell-body { height: 1fr; }
    #sidebar { width: 32; height: 1fr; padding: 0 1; border-right: solid $primary; }
    #main-pane { width: 1fr; height: 1fr; padding: 0 1; }
    #data-table { height: 1fr; }
    .section-title { text-style: bold; margin-top: 1; }
    .field-label { margin-top: 1; }
    .field-column { width: 1fr; height: auto; }
    #view-title { text-style: bold; height: auto; }
    #view-subtitle { color: $text-muted; height: auto; }
    #view-empty { height: auto; padding: 1 0; }
    #standalone-panel, #provenance-line { height: auto; }
    #status-area { height: auto; margin-top: 1; }
    #assistant-pane { height: auto; color: $text-muted; }
    #assistant-input { height: 1; }
    #open-pane, #create-pane { height: 1fr; padding: 1 2; }
    #open-form, #create-form { height: auto; }
    .button-row { height: auto; margin-top: 1; }
    .button-row Button { margin-right: 1; }
    .message { height: auto; margin-top: 1; color: $warning; }
    .splash-title { text-style: bold; height: auto; }
    .splash-subtitle { color: $text-muted; height: auto; }
    #help-dialog {
        width: 78;
        height: auto;
        padding: 1 2;
        border: solid $primary;
        background: $surface;
    }
    #help-title { text-style: bold; height: auto; }
    #help-text { height: auto; }
    """

    TITLE = "Dornkirk TUI"

    def __init__(
        self,
        *,
        session: TournamentSession | None = None,
        startup_path: str | Path | None = None,
        create_new: bool = False,
        artifact_hint: str | Path | None = None,
    ) -> None:
        super().__init__()
        self.session: TournamentSession = (
            TournamentSession(assistant=DisconnectedAssistant()) if session is None else session
        )
        self._startup_path = None if startup_path is None else str(startup_path)
        self._create_new = create_new
        self._artifact_hint = artifact_hint
        self._initial_mode = "open"
        self._initial_path = self._startup_path or ""
        self._initial_message = ""

    def _open_session(self, path: str) -> str | None:
        try:
            self.session.open_tournament(path, artifact_hint=self._artifact_hint)
        except SessionError as exc:
            return str(exc)
        return None

    def _prepare_initial_mode(self) -> None:
        if self.session.is_open:
            self._initial_mode = "shell"
            return
        if self._startup_path and not self._create_new:
            error = self._open_session(self._startup_path)
            if error is None:
                self._initial_mode = "shell"
            else:
                self._initial_mode = "open"
                self._initial_path = self._startup_path
                self._initial_message = error
            return
        if self._create_new:
            self._initial_mode = "create"
            self._initial_path = self._startup_path or ""
            return
        self._initial_mode = "open"
        self._initial_path = self._startup_path or ""

    def get_default_screen(self) -> DornkirkRootScreen:
        self._prepare_initial_mode()
        return DornkirkRootScreen(
            initial_mode=self._initial_mode,
            initial_path=self._initial_path,
            initial_message=self._initial_message,
        )

    def _root(self) -> DornkirkRootScreen:
        root = self.screen
        assert isinstance(root, DornkirkRootScreen)
        return root

    def try_open(self, path: str) -> str | None:
        """Open a path from a pane; returns an error message on failure."""

        error = self._open_session(path)
        if error is not None:
            return error
        self.show_shell()
        return None

    def try_create(
        self,
        *,
        path: str,
        name: str,
        ruleset_identifier: str,
        ruleset_version: str,
        planned_rounds: int,
        default_bye_spread: int,
        default_forfeit_spread: int,
        division_name: str,
        players: Sequence[PlayerEntry],
    ) -> str | None:
        """Create a tournament from a pane; returns an error message on failure."""

        try:
            self.session.create_tournament(
                path,
                name=name,
                ruleset_identifier=ruleset_identifier,
                ruleset_version=ruleset_version,
                planned_rounds=planned_rounds,
                default_bye_spread=default_bye_spread,
                default_forfeit_spread=default_forfeit_spread,
                division_name=division_name,
                players=players,
                artifact_hint=self._artifact_hint,
            )
        except SessionError as exc:
            return str(exc)
        self.show_shell()
        return None

    def show_shell(self) -> None:
        self._root().show_shell()

    def show_open(self, *, initial_path: str = "", message: str = "") -> None:
        """Close any open tournament and show the open/create launcher."""

        self.session.close()
        self._root().show_open(initial_path=initial_path, message=message)

    def show_create(self, *, initial_path: str = "") -> None:
        self._root().show_create(initial_path=initial_path)

    def on_unmount(self) -> None:
        self.session.close()


class OpenPane(VerticalScroll):
    """Open an existing tournament file or move to the create-new form."""

    def __init__(self, *, initial_path: str = "", message: str = "") -> None:
        super().__init__(id="open-pane")
        self._initial_path = initial_path
        self._initial_message = message

    def compose(self) -> ComposeResult:
        yield Static("Dornkirk TUI", id="open-title", classes="splash-title", markup=False)
        yield Static(
            "Open an existing tournament database (.db) or create a new tournament.",
            id="open-subtitle",
            classes="splash-subtitle",
            markup=False,
        )
        with Vertical(id="open-form"):
            yield Static("Tournament database path", classes="field-label", markup=False)
            yield Input(
                value=self._initial_path,
                placeholder="/path/to/tournament.db",
                id="path-input",
            )
            with Horizontal(classes="button-row"):
                yield Button("Open", id="open-button", variant="primary")
                yield Button("Create new...", id="open-create-button")
                yield Button("Quit", id="quit-button")
            yield Static("", id="open-message", classes="message", markup=False)

    def on_mount(self) -> None:
        self.query_one("#open-message", Static).update(self._initial_message)

    def reset(self, *, initial_path: str, message: str) -> None:
        self.query_one("#path-input", Input).value = initial_path
        self.query_one("#open-message", Static).update(message)

    def focus_primary(self) -> None:
        self.query_one("#path-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "path-input":
            event.stop()
            self.attempt_open()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "open-button":
            self.attempt_open()
        elif event.button.id == "open-create-button":
            self.trigger_create()
        elif event.button.id == "quit-button":
            self.app.exit()

    def attempt_open(self) -> None:
        raw_path = self.query_one("#path-input", Input).value
        error = _tui_app(self).try_open(raw_path)
        if error is not None:
            self.query_one("#open-message", Static).update(error)

    def trigger_create(self) -> None:
        initial_path = self.query_one("#path-input", Input).value.strip()
        _tui_app(self).show_create(initial_path=initial_path)


class CreatePane(VerticalScroll):
    """Basic create-new-tournament form routed through TournamentSession."""

    def __init__(self, *, initial_path: str = "") -> None:
        super().__init__(id="create-pane")
        self._initial_path = initial_path

    def compose(self) -> ComposeResult:
        yield Static("Create tournament", id="create-title", classes="splash-title", markup=False)
        yield Static(
            "Create a real tournament .db through public application APIs. "
            "Ctrl+S submits; Escape goes back.",
            id="create-subtitle",
            classes="splash-subtitle",
            markup=False,
        )
        with Vertical(id="create-form"):
            yield Static("Tournament database path", classes="field-label", markup=False)
            yield Input(
                value=self._initial_path,
                placeholder="/path/to/new-tournament.db",
                id="create-path",
            )
            yield Static("Tournament name", classes="field-label", markup=False)
            yield Input(placeholder="Spring Open", id="create-name")
            with Horizontal(id="ruleset-row"):
                with Vertical(classes="field-column"):
                    yield Static("Ruleset identifier", classes="field-label", markup=False)
                    yield Input(value="wespa", id="create-ruleset-id")
                with Vertical(classes="field-column"):
                    yield Static("Ruleset version", classes="field-label", markup=False)
                    yield Input(value="0.1", id="create-ruleset-version")
            with Horizontal(id="format-row"):
                with Vertical(classes="field-column"):
                    yield Static("Planned rounds", classes="field-label", markup=False)
                    yield Input(value="5", id="create-planned-rounds")
                with Vertical(classes="field-column"):
                    yield Static("Default bye spread", classes="field-label", markup=False)
                    yield Input(value="100", id="create-bye-spread")
                with Vertical(classes="field-column"):
                    yield Static("Default forfeit spread", classes="field-label", markup=False)
                    yield Input(value="-100", id="create-forfeit-spread")
            yield Static("Division name", classes="field-label", markup=False)
            yield Input(value="Open", id="create-division")
            yield Static(
                "Players (optional, one per line: Name | rating | country | wespa_id)",
                classes="field-label",
                markup=False,
            )
            yield TextArea(
                placeholder="Alice | 1800 | USA | W1\nBob",
                id="create-players",
            )
            with Horizontal(classes="button-row"):
                yield Button("Create tournament", id="create-button", variant="primary")
                yield Button("Back", id="back-button")
            yield Static("", id="create-message", classes="message", markup=False)

    def set_initial_path(self, initial_path: str) -> None:
        self.query_one("#create-path", Input).value = initial_path
        self.query_one("#create-message", Static).update("")

    def focus_primary(self) -> None:
        self.query_one("#create-path", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "create-button":
            self.submit()
        elif event.button.id == "back-button":
            self.go_back()

    def show_message(self, message: str) -> None:
        self.query_one("#create-message", Static).update(message)

    def submit(self) -> None:
        try:
            path = self.query_one("#create-path", Input).value
            name = self.query_one("#create-name", Input).value
            ruleset_identifier = self.query_one("#create-ruleset-id", Input).value
            ruleset_version = self.query_one("#create-ruleset-version", Input).value
            planned_rounds = _parse_int(
                self.query_one("#create-planned-rounds", Input).value,
                "Planned rounds",
            )
            if planned_rounds <= 0:
                raise ValueError("Planned rounds must be a positive integer.")
            default_bye_spread = _parse_int(
                self.query_one("#create-bye-spread", Input).value,
                "Default bye spread",
            )
            default_forfeit_spread = _parse_int(
                self.query_one("#create-forfeit-spread", Input).value,
                "Default forfeit spread",
            )
            division_name = self.query_one("#create-division", Input).value
            players = parse_player_lines(self.query_one("#create-players", TextArea).text)
        except ValueError as exc:
            self.show_message(str(exc))
            return

        error = _tui_app(self).try_create(
            path=path,
            name=name,
            ruleset_identifier=ruleset_identifier,
            ruleset_version=ruleset_version,
            planned_rounds=planned_rounds,
            default_bye_spread=default_bye_spread,
            default_forfeit_spread=default_forfeit_spread,
            division_name=division_name,
            players=players,
        )
        if error is not None:
            self.show_message(error)

    def go_back(self) -> None:
        initial_path = self.query_one("#create-path", Input).value.strip()
        _tui_app(self).show_open(initial_path=initial_path)


class HelpScreen(ModalScreen[None]):
    """Keyboard help overlay."""

    BINDINGS: ClassVar[list[BindingEntry]] = [
        Binding("escape", "close_help", "Close", priority=True),
        Binding("?", "close_help", "Close", priority=True),
        Binding("h", "close_help", "Close", priority=True),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="help-dialog"):
            yield Static("Dornkirk TUI help", id="help-title", markup=False)
            yield Static(HELP_TEXT, id="help-text", markup=False)
            yield Button("Close", id="help-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "help-close":
            event.stop()
            self.action_close_help()

    def action_close_help(self) -> None:
        self.dismiss(None)


class ShellPane(Vertical):
    """Main structured tournament browser pane."""

    def __init__(self) -> None:
        super().__init__(id="shell-pane")
        self._view = "roster"
        self._status = "Ready."

    def compose(self) -> ComposeResult:
        yield Static(id="context-bar", markup=False)
        with Horizontal(id="shell-body"):
            with Vertical(id="sidebar"):
                yield Static("Divisions  ([ / ])", classes="section-title", markup=False)
                yield Static(id="division-list", markup=False)
                yield Static("Rounds  (p / n)", classes="section-title", markup=False)
                yield Static(id="round-info", markup=False)
                yield Static("Conversation", classes="section-title", markup=False)
                yield Static(id="assistant-pane", markup=False)
                yield Input(
                    disabled=True,
                    placeholder="Assistant unavailable (E8.2/E8.3)",
                    id="assistant-input",
                )
                yield Static(id="status-area", markup=False)
            with Vertical(id="main-pane"):
                yield Static(id="view-title", markup=False)
                yield Static(id="view-subtitle", markup=False)
                yield DataTable(id="data-table")
                yield Static(id="view-empty", markup=False)
                yield Static(id="standalone-panel", markup=False)
                yield Static(id="provenance-line", markup=False)

    def activate(self) -> None:
        session = _tui_app(self).session
        self._status = session.status_note
        self._render_shell()

    def show_view(self, view: str) -> None:
        if view not in VIEW_NAMES:
            return
        self._view = view
        self._render_shell(status=f"View: {view.title()}")

    def _render_shell(self, *, status: str | None = None) -> None:
        session = _tui_app(self).session
        if status is not None:
            self._status = status
        header = session.header()
        context_lines = [
            f"{header.tournament_name} | status: {header.status} | "
            f"version: {header.state_version} | ruleset: {header.ruleset} | "
            f"planned rounds: {header.planned_rounds}",
            f"File: {header.path} | Division: {header.division_name} "
            f"({header.division_position}) | {header.round_label}",
        ]
        if header.artifact_hint is not None:
            context_lines.append(
                f"Artifacts hint: {header.artifact_hint} (browser/opening arrives in E8.3)"
            )
        self.query_one("#context-bar", Static).update("\n".join(context_lines))

        division_lines: list[str] = []
        choices = session.division_choices()
        selected_index = session.selected_division_index
        if not choices:
            division_lines.append("No divisions.")
        else:
            for choice in choices:
                marker = ">" if choice.index == selected_index else " "
                division_lines.append(
                    f"{marker} {choice.index + 1}. {choice.name} "
                    f"({choice.player_count}p, {choice.round_count}r)"
                )
        self.query_one("#division-list", Static).update("\n".join(division_lines))

        round_lines: list[str] = []
        rounds = session.round_choices()
        if session.selected_division_name is None:
            round_lines.append("No division selected.")
        elif not rounds:
            round_lines.append(f"No rounds yet (planned {header.planned_rounds}).")
        else:
            for round_choice in rounds:
                marker = ">" if round_choice.number == session.selected_round_number else " "
                round_lines.append(
                    f"{marker} {round_choice.number}. Round {round_choice.number} - "
                    f"{round_choice.status}"
                )
        self.query_one("#round-info", Static).update("\n".join(round_lines))

        self.query_one("#assistant-pane", Static).update(f"Assistant: {header.assistant_status}")
        self.query_one("#status-area", Static).update(f"Status: {self._status}")

        if self._view == "roster":
            self._render_roster()
        elif self._view == "pairings":
            self._render_pairings()
        elif self._view == "results":
            self._render_results()
        elif self._view == "standings":
            self._render_standings()

    def _set_status(self, message: str) -> None:
        self._status = message
        self.query_one("#status-area", Static).update(f"Status: {message}")

    def _hide_secondary_panels(self) -> None:
        standalone = self.query_one("#standalone-panel", Static)
        standalone.update("")
        standalone.display = False
        provenance = self.query_one("#provenance-line", Static)
        provenance.update("")
        provenance.display = False

    def _set_table(
        self,
        columns: tuple[str, ...],
        rows: Sequence[tuple[str, ...]],
        empty_message: str,
    ) -> None:
        table = self.query_one("#data-table", DataTable)
        empty = self.query_one("#view-empty", Static)
        previous_row = table.cursor_row if table.row_count else 0
        table.clear(columns=True)
        if rows:
            table.add_columns(*columns)
            for row in rows:
                table.add_row(*row)
            table.display = True
            empty.update("")
            empty.display = False
            table.move_cursor(
                row=min(previous_row, len(rows) - 1),
                column=0,
                animate=False,
                scroll=False,
            )
            table.focus()
        else:
            table.display = False
            empty.update(empty_message or "No rows to display.")
            empty.display = True

    def _render_roster(self) -> None:
        view = _tui_app(self).session.roster_view()
        division = view.division_name or "-"
        self.query_one("#view-title", Static).update("Roster")
        self.query_one("#view-subtitle", Static).update(
            f"Division: {division} | {len(view.rows)} player(s)"
        )
        self._hide_secondary_panels()
        rows = tuple(
            (
                str(row.display_number),
                row.player_name,
                row.details,
                row.status,
            )
            for row in view.rows
        )
        self._set_table(("No.", "Player", "Details", "Status"), rows, view.message)

    def _render_pairings(self) -> None:
        session = _tui_app(self).session
        view = session.pairings_view()
        division = session.selected_division_name or "-"
        if view.round_number is None:
            subtitle = f"Division: {division} | no round"
        else:
            subtitle = f"Division: {division} | Round {view.round_number} ({view.round_status})"
        self.query_one("#view-title", Static).update("Pairings")
        self.query_one("#view-subtitle", Static).update(subtitle)
        rows = tuple(
            (
                str(board.board_number),
                board.player_1,
                board.player_2,
                board.first,
                board.outcome,
                board.status,
            )
            for board in view.boards
        )
        empty_message = view.message
        if not rows and not empty_message:
            empty_message = "No boards in this round."
        self._set_table(
            ("Board", "Player 1", "Player 2", "First", "Outcome", "Status"),
            rows,
            empty_message,
        )
        provenance = self.query_one("#provenance-line", Static)
        if view.round_number is not None:
            provenance.update(f"Pairing provenance: {view.provenance}")
            provenance.display = True
        else:
            provenance.update("")
            provenance.display = False
        standalone = self.query_one("#standalone-panel", Static)
        standalone_lines = [
            f"{row.kind}: {row.player} (spread {row.spread})" for row in view.standalone
        ]
        if standalone_lines:
            standalone.update("Standalone outcomes:\n" + "\n".join(standalone_lines))
        else:
            standalone.update("Standalone outcomes: none")
        standalone.display = view.round_number is not None

    def _render_results(self) -> None:
        session = _tui_app(self).session
        view = session.results_view()
        division = session.selected_division_name or "-"
        self.query_one("#view-title", Static).update("Results")
        self.query_one("#view-subtitle", Static).update(
            f"Division: {division} | {len(view.rows)} round(s)"
        )
        self._hide_secondary_panels()
        rows = tuple(
            (str(row.round_number), row.status, row.progress, row.results) for row in view.rows
        )
        self._set_table(("Round", "Status", "Progress", "Results"), rows, view.message)

    def _render_standings(self) -> None:
        session = _tui_app(self).session
        view = session.standings_view()
        division = session.selected_division_name or "-"
        self.query_one("#view-title", Static).update("Standings")
        self.query_one("#view-subtitle", Static).update(
            f"Division: {division} | ruleset {view.ruleset} | {len(view.rows)} player(s)"
        )
        self._hide_secondary_panels()
        rows = tuple(
            (
                str(row.rank),
                str(row.display_number),
                row.player_name,
                row.player_status,
                row.points,
                str(row.wins),
                str(row.draws),
                str(row.losses),
                str(row.byes),
                str(row.forfeits),
                str(row.games_played),
                str(row.spread),
            )
            for row in view.rows
        )
        self._set_table(
            (
                "Rank",
                "No.",
                "Player",
                "Status",
                "Pts",
                "W",
                "D",
                "L",
                "Byes",
                "Forfeits",
                "Games",
                "Spread",
            ),
            rows,
            view.message,
        )

    def next_division(self) -> None:
        session = _tui_app(self).session
        if session.next_division():
            self._render_shell(status=f"Division: {session.selected_division_name or '-'}")
        elif session.division_count == 0:
            self._render_shell(status="No divisions in this tournament.")
        else:
            self._render_shell(status="Already at last division.")

    def previous_division(self) -> None:
        session = _tui_app(self).session
        if session.previous_division():
            self._render_shell(status=f"Division: {session.selected_division_name or '-'}")
        elif session.division_count == 0:
            self._render_shell(status="No divisions in this tournament.")
        else:
            self._render_shell(status="Already at first division.")

    def next_round(self) -> None:
        session = _tui_app(self).session
        if session.next_round():
            self._render_shell(status=f"Round {session.selected_round_number}")
        elif not session.round_numbers:
            self._render_shell(status="No rounds available in this division.")
        else:
            self._render_shell(status="Already at last round.")

    def previous_round(self) -> None:
        session = _tui_app(self).session
        if session.previous_round():
            self._render_shell(status=f"Round {session.selected_round_number}")
        elif not session.round_numbers:
            self._render_shell(status="No rounds available in this division.")
        else:
            self._render_shell(status="Already at first round.")

    def refresh_data(self) -> None:
        session = _tui_app(self).session
        try:
            result = session.refresh()
        except SessionError as exc:
            self._set_status(f"Refresh failed: {exc}")
            return
        self._render_shell(status=result.message)


class DornkirkRootScreen(Screen[None]):
    """Single root screen switching between open/create/shell panes."""

    BINDINGS: ClassVar[list[BindingEntry]] = [
        Binding("1", "show_view('roster')", "Roster"),
        Binding("2", "show_view('pairings')", "Pairings"),
        Binding("3", "show_view('results')", "Results"),
        Binding("4", "show_view('standings')", "Standings"),
        Binding("[", "previous_division", "Prev division"),
        Binding("]", "next_division", "Next division"),
        Binding("p", "previous_round", "Prev round"),
        Binding("n", "next_round", "Next round"),
        Binding("r", "refresh", "Refresh"),
        Binding("?", "help", "Help"),
        Binding("h", "help", "Help", show=False),
        Binding("o", "open_other", "Open/Create"),
        Binding("q", "quit_app", "Quit"),
        Binding("ctrl+n", "new_tournament", "Create new", show=False),
        Binding("ctrl+s", "submit_create", "Create", show=False),
        Binding("escape", "back", "Back", show=False),
        Binding("ctrl+q", "quit_app", "Quit", show=False),
    ]

    def __init__(
        self,
        *,
        initial_mode: str = "open",
        initial_path: str = "",
        initial_message: str = "",
    ) -> None:
        super().__init__()
        self._mode = initial_mode
        self._initial_path = initial_path
        self._initial_message = initial_message

    def _tui_app(self) -> DornkirkTuiApp:
        app = self.app
        assert isinstance(app, DornkirkTuiApp)
        return app

    def compose(self) -> ComposeResult:
        yield Header()
        yield OpenPane(
            initial_path=self._initial_path,
            message=self._initial_message,
        )
        yield CreatePane(initial_path=self._initial_path)
        yield ShellPane()
        yield Footer()

    def on_mount(self) -> None:
        self._apply_mode(self._mode)

    def _apply_mode(self, mode: str) -> None:
        self._mode = mode
        open_pane = self.query_one(OpenPane)
        create_pane = self.query_one(CreatePane)
        shell_pane = self.query_one(ShellPane)
        open_pane.display = mode == "open"
        create_pane.display = mode == "create"
        shell_pane.display = mode == "shell"
        if mode == "open":
            open_pane.focus_primary()
        elif mode == "create":
            create_pane.focus_primary()
        elif mode == "shell":
            shell_pane.activate()

    def show_shell(self) -> None:
        self._apply_mode("shell")

    def show_open(self, *, initial_path: str = "", message: str = "") -> None:
        self.query_one(OpenPane).reset(initial_path=initial_path, message=message)
        self._apply_mode("open")

    def show_create(self, *, initial_path: str = "") -> None:
        self.query_one(CreatePane).set_initial_path(initial_path)
        self._apply_mode("create")

    def action_show_view(self, view: str) -> None:
        if self._mode == "shell":
            self.query_one(ShellPane).show_view(view)

    def action_next_division(self) -> None:
        if self._mode == "shell":
            self.query_one(ShellPane).next_division()

    def action_previous_division(self) -> None:
        if self._mode == "shell":
            self.query_one(ShellPane).previous_division()

    def action_next_round(self) -> None:
        if self._mode == "shell":
            self.query_one(ShellPane).next_round()

    def action_previous_round(self) -> None:
        if self._mode == "shell":
            self.query_one(ShellPane).previous_round()

    def action_refresh(self) -> None:
        if self._mode == "shell":
            self.query_one(ShellPane).refresh_data()

    def action_help(self) -> None:
        if self._mode == "shell":
            self._tui_app().push_screen(HelpScreen())

    def action_open_other(self) -> None:
        if self._mode == "shell":
            session = self._tui_app().session
            initial_path = str(session.path or "")
            self._tui_app().show_open(
                initial_path=initial_path,
                message="Closed current tournament. Open another or create a new one.",
            )

    def action_new_tournament(self) -> None:
        if self._mode == "open":
            self.query_one(OpenPane).trigger_create()

    def action_submit_create(self) -> None:
        if self._mode == "create":
            self.query_one(CreatePane).submit()

    def action_back(self) -> None:
        if self._mode == "create":
            self.query_one(CreatePane).go_back()

    def action_quit_app(self) -> None:
        self.app.exit()


def run_tui(
    *,
    path: str | Path | None = None,
    create_new: bool = False,
    artifact_hint: str | Path | None = None,
) -> int:
    """Launch the Textual app and always close the session/repository."""

    session = TournamentSession(assistant=DisconnectedAssistant())
    app = DornkirkTuiApp(
        session=session,
        startup_path=path,
        create_new=create_new,
        artifact_hint=artifact_hint,
    )
    try:
        app.run()
    finally:
        session.close()
    return 0


__all__ = [
    "HELP_TEXT",
    "CreatePane",
    "DornkirkRootScreen",
    "DornkirkTuiApp",
    "HelpScreen",
    "OpenPane",
    "ShellPane",
    "run_tui",
]
