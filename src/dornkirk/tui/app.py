"""Textual shell, structured views, score entry, and pending review for E8.2.

All panes and widgets talk only to :class:`dornkirk.tui.session.TournamentSession`;
they never open SQLite, run SQL, or call assistant/provider SDKs. Textual is an
optional dependency imported only by this module and the package entry point.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widget import Widget
from textual.widgets import Button, DataTable, Footer, Header, Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from dornkirk.tui.session import (
    VIEW_NAMES,
    AmbiguousPlayerChoice,
    AssistantStatus,
    ConversationTurn,
    DisconnectedAssistant,
    HudFocus,
    PendingActionOutcome,
    PendingBulkOutcome,
    PendingFailureReview,
    PendingReviewItem,
    PendingReviewKind,
    PlayerEntry,
    PlayerRegistrationPlan,
    ScoreBoard,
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
  b        Open the configured artifact path (HTML file or run directory
           containing index.html, report.html, or batch_report.html) in the
           system browser/handler
  q        Quit

Conversation (default mode; c focuses the input; Enter sends)
  c        Focus the conversation input when an assistant is available
  Esc      Leave chat mode for the HUD/command keys below
  m        Open the command menu for the non-chat actions
  Enter    Send the typed message (send happens off the UI event loop;
           busy/progress is shown; failures and structured errors display)
  d        Open the hidden Assistant debug view with full tool-call and
           structured-result details for the latest turn (Esc closes)
  Your messages are shown in blue in the full-width chat; the chat scrolls
  to the newest message automatically and assistant actions update the HUD.
  The conversation pane shows assistant prose, clarification candidates,
  pending proposal/group IDs (press v to review/confirm/reject), and errors.
  History is memory-only and reset when a tournament is opened/closed.
  Single-key shortcuts are ignored while typing in any input field.
  Structured browsing, score entry, pending review, and artifact opening
  all work when the assistant is disconnected or a provider fails.

Score entry (e or s)
  e or s   Open score entry for the selected round (from Pairings, starts
           on the highlighted board; otherwise the next unresolved board)
  F2 / F3  Previous / next board inside score entry (also PgUp / PgDn)
  Enter    Submit scores and advance to the next unresolved board
  Tab      Move between score fields
  Ctrl+N   No-show / bye-forfeit entry for the current unresolved board
  Ctrl+G   Return to game score / correction entry
  Esc      Close score entry and return to structured views
  Resolved game boards open in correction mode with current scores prefilled;
  recorded bye/forfeit boards let you correct the spreads. Routine score
  entries execute immediately with human attribution; errors stay inline
  without changing state.

Pending proposals/groups (v)
  v        Review pending assistant/human proposals and sequential groups
  c        Confirm selected proposal/group (per-item group results shown)
  x        Reject/dismiss selected proposal/group (no state/audit change)
  a        Confirm every pending proposal/group as one package
  z        Reject all pending proposals/groups without changing state
  r        Refresh pending reviews and current snapshot
  Esc      Close pending review and return to structured views
  No model call or provider connection is needed; stale items show clear
  errors and apply nothing.

Create/open notes
  Open an existing tournament .db path from the launcher (any valid
  tournament database, including simulation runner output).
  Create a new tournament with name, ruleset, planned rounds, spreads,
  division, and optional player lines:
      Name | rating | country | wespa_id
  In the create form use Ctrl+S to submit and Escape to go back.
  WESPA lookup accepts a unique partial-name match automatically; when a
  name matches 2-5 players, a chooser asks which player to use (or leaves
  the entry unverified). More than 5 matches require a more specific name
  or a WESPA id.
  Escape or ? closes this help.

Assistant / BYOK
  Launch with --artifacts PATH to enable external artifact opening (b).
  Launch with --artifact-dir DIR (or set DORNKIRK_ARTIFACT_DIR) to authorize
  the assistant to write HTML reports into that directory; matching generated
  files are overwritten and b opens the refreshed index.html. The explicit
  flag takes precedence over the environment variable.
  Set DORNKIRK_LLM_BASE_URL, DORNKIRK_LLM_MODEL, and DORNKIRK_LLM_API_KEY
  to connect the default CLI to a BYOK OpenAI-compatible/DeepSeek endpoint;
  missing/invalid configuration leaves the assistant disconnected with a
  clear status. Optional DORNKIRK_LLM_MAX_ITERATIONS,
  DORNKIRK_LLM_MAX_TOOL_CALLS_PER_ITERATION, and DORNKIRK_LLM_MAX_TOOL_CALLS
  override the default 16/32/64 turn bounds. Keys and transcripts never
  enter the tournament database.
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


USER_MESSAGE_STYLE = "bold blue"


def _format_conversation_log(turns: Sequence[ConversationTurn]) -> Text:
    text = Text()
    if not turns:
        return Text("No conversation yet.")
    rendered_turns = turns[-12:]
    for index, turn in enumerate(rendered_turns):
        text.append(f"You: {turn.user_message}", style=USER_MESSAGE_STYLE)
        text.append("\n")
        if turn.assistant_text:
            text.append(f"Assistant: {turn.assistant_text}\n")
        else:
            text.append("Assistant: (no prose returned)\n")
        for artifact in turn.query_artifacts:
            text.append(
                f"  [query] {artifact.operation} ({artifact.tool_name}) "
                f"handle {artifact.result_handle}\n"
            )
        for clarification in turn.clarifications:
            text.append(f"  [clarification/{clarification.kind}] {clarification.message}\n")
        for note in turn.pending_notifications:
            text.append(
                f"  [{note.kind} pending] {note.identifier} {note.operation} "
                f"[policy {note.confirmation_policy}] — press v to review\n"
            )
        if turn.pending_notifications:
            bulk_hint = (
                " (or 'approve all' / 'reject all' for every pending item)"
                if len(turn.pending_notifications) > 1
                else ""
            )
            text.append(
                f"Approval needed: reply 'approve' or 'reject'{bulk_hint} in chat "
                "(or press v to review).\n",
                style="bold yellow",
            )
        for generated in turn.generated_artifacts:
            text.append(
                f"  [html artifacts] wrote {len(generated.files)} file(s) to "
                f"{generated.output_directory} (index: {generated.index})\n"
            )
        for error in turn.errors:
            text.append(f"  [error/{error.category}] {error.name}: {error.message}\n")
        for conflict in turn.conflicts:
            text.append(f"  [conflict] {conflict}\n")
        if index + 1 < len(rendered_turns):
            text.append("\n")
    return text


def _format_conversation_structured(turns: Sequence[ConversationTurn]) -> str:
    if not turns:
        return "No structured assistant results yet."
    turn = turns[-1]
    lines = [
        "Structured result of latest turn (shown independently of model prose):",
        f"ok={turn.ok} | iterations={turn.iterations} | tool_calls={turn.tool_call_count} "
        f"| finish={turn.finish_reason or '-'}",
    ]
    if turn.query_artifacts:
        lines.append("")
        lines.append(f"Grounded engine query artifacts ({len(turn.query_artifacts)}):")
        for index, artifact in enumerate(turn.query_artifacts, start=1):
            lines.append(
                f"  Artifact {index}: operation={artifact.operation} "
                f"tool={artifact.tool_name} handle={artifact.result_handle}"
            )
            lines.append("  Full engine result JSON:")
            lines.append(artifact.result_json)
    else:
        lines.append("Grounded engine query artifacts: none")
    if turn.generated_artifacts:
        lines.append("")
        lines.append(f"Generated HTML artifacts ({len(turn.generated_artifacts)}):")
        for generated in turn.generated_artifacts:
            lines.append(
                f"  - output_directory={generated.output_directory} "
                f"index={generated.index} files={len(generated.files)} "
                f"overwritten={len(generated.overwritten)}"
            )
            lines.extend(f"    {path}" for path in generated.files)
    if turn.clarifications:
        lines.append("")
        lines.append(f"Clarifications / candidates / conflicts ({len(turn.clarifications)}):")
        for clarification in turn.clarifications:
            lines.append(
                f"  - {clarification.kind} "
                f"(reference={clarification.reference_kind or '-'}, "
                f"query={clarification.query or '-'}): {clarification.message}"
            )
            lines.append(clarification.full_json)
    if turn.pending_notifications:
        lines.append("")
        lines.append(
            "Pending proposals/groups (confirm/reject with v; no model call needed; "
            "model cannot confirm):"
        )
        for note in turn.pending_notifications:
            lines.append(
                f"  - {note.kind} {note.identifier}: {note.operation} "
                f"[policy {note.confirmation_policy}] {note.description}"
            )
            if note.group_id is not None:
                lines.append(f"    group_id={note.group_id} items={note.item_count}")
            if note.proposal_ids:
                lines.append(f"    proposal_ids={', '.join(note.proposal_ids)}")
            for failure in note.failures:
                lines.append(f"    planning failure: {failure}")
            lines.append(note.detail_json)
    if turn.conflicts:
        lines.append("")
        lines.append(f"Conflicts ({len(turn.conflicts)}):")
        lines.extend(f"  - {conflict}" for conflict in turn.conflicts)
    if turn.errors:
        lines.append("")
        lines.append(f"Errors ({len(turn.errors)}):")
        for error in turn.errors:
            operation = f" operation={error.operation}" if error.operation else ""
            tool_name = f" tool={error.tool_name}" if error.tool_name else ""
            lines.append(
                f"  - [{error.category}] {error.name}{operation}{tool_name}: {error.message}"
            )
    return "\n".join(lines)


class DornkirkTuiApp(App[None]):
    """Keyboard-first Textual app for opening/creating and browsing tournaments."""

    CSS = """
    #context-bar { height: auto; padding: 0 1; background: $boost; }
    #shell-pane { height: 1fr; }
    #shell-body { height: 1fr; }
    #sidebar { width: 44; height: 1fr; padding: 0 1; border-right: solid $primary; }
    #sidebar .section-title { margin-top: 0; }
    #main-pane { width: 1fr; height: 1fr; padding: 0 1; }
    #data-table { height: 1fr; }
    .section-title { text-style: bold; margin-top: 1; }
    .field-label { margin-top: 1; }
    .field-column { width: 1fr; height: auto; }
    #view-title { text-style: bold; height: auto; }
    #view-subtitle { color: $text-muted; height: auto; }
    #view-empty { height: auto; padding: 1 0; }
    #standalone-panel, #provenance-line { height: auto; }
    #status-area { height: auto; }
    #assistant-pane { height: auto; color: $text-muted; }
    #assistant-progress { height: auto; color: $warning; }
    #assistant-dock {
        height: 50%;
        min-height: 12;
        max-height: 24;
        padding: 0 1;
        border-top: solid $primary;
    }
    #assistant-header { height: 1; }
    #conversation-title { width: 1fr; text-style: bold; height: 1; }
    #artifact-button { width: 22; height: 1; min-width: 22; border: none; padding: 0; }
    #debug-button { width: 12; height: 1; min-width: 12; border: none; padding: 0; }
    #conversation-scroll {
        width: 1fr;
        height: 1fr;
        border: solid $primary;
        padding: 0 1;
    }
    #assistant-input {
        width: 1fr;
        height: 1;
        border: none;
        padding: 0 1;
        background: $boost;
    }
    #conversation-log { height: auto; }
    #open-pane, #create-pane { height: 1fr; padding: 1 2; }
    #open-form, #create-form { height: auto; }
    .button-row { height: auto; margin-top: 1; }
    .button-row Button { margin-right: 1; }
    .message { height: auto; margin-top: 1; color: $warning; }
    .splash-title { text-style: bold; height: auto; }
    .splash-subtitle { color: $text-muted; height: auto; }
    #help-dialog {
        width: 88;
        height: auto;
        padding: 1 2;
        border: solid $primary;
        background: $surface;
    }
    #help-title { text-style: bold; height: auto; }
    #help-text { height: auto; }
    #assistant-debug-screen, #candidate-dialog, #command-menu-dialog {
        padding: 1 2;
        background: $surface;
    }
    #assistant-debug-title, #candidate-title, #command-menu-title {
        text-style: bold;
        height: auto;
    }
    #assistant-debug-subtitle, #candidate-subtitle, #command-menu-subtitle {
        color: $text-muted;
        height: auto;
        margin-top: 1;
    }
    #assistant-debug-scroll {
        height: 1fr;
        margin-top: 1;
        border: solid $primary;
        padding: 0 1;
    }
    #assistant-debug-content { height: auto; }
    #candidate-dialog {
        width: 88;
        height: auto;
        max-height: 90%;
        padding: 1 2;
        border: solid $primary;
        background: $surface;
    }
    #candidate-list, #command-menu-list { height: auto; max-height: 14; margin-top: 1; }
    #candidate-hint, #command-menu-hint { color: $text-muted; height: auto; margin-top: 1; }
    #score-screen, #pending-screen {
        padding: 1 2;
        background: $surface;
    }
    #score-title, #pending-title { text-style: bold; height: auto; }
    #score-context, #score-board, #score-current, #score-message,
    #pending-subtitle, #pending-empty, #pending-result {
        height: auto;
        margin-top: 1;
    }
    #score-message, #pending-result { color: $warning; }
    #score-game-fields, #score-noshow-fields { height: auto; }
    #noshow-spread-row { height: auto; }
    #pending-list { height: 8; margin-top: 1; }
    #pending-preview-scroll {
        height: 1fr;
        margin-top: 1;
        border: solid $primary;
        padding: 0 1;
    }
    #pending-preview { height: auto; }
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
        for screen in reversed(self.screen_stack):
            if isinstance(screen, DornkirkRootScreen):
                return screen
        raise RuntimeError("Dornkirk root screen is not mounted")

    def refresh_shell(self) -> None:
        """Re-render the shell behind any modal screen from the current session."""

        if not self.session.is_open:
            return
        try:
            shell = self._root().query_one(ShellPane)
        except Exception:
            return
        shell.refresh_from_session()

    def apply_hud_focus(self, focus: HudFocus, *, status: str | None = None) -> None:
        """Apply assistant/pending HUD focus to the shell without changing data."""

        if not self.session.is_open:
            return
        try:
            shell = self._root().query_one(ShellPane)
        except Exception:
            return
        shell.apply_hud_focus(focus, status=status)

    def try_open(self, path: str) -> str | None:
        """Open a path from a pane; returns an error message on failure."""

        error = self._open_session(path)
        if error is not None:
            return error
        self.show_shell()
        return None

    def prepare_create(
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
    ) -> tuple[PlayerRegistrationPlan | None, str | None]:
        """Validate the create form and preflight roster lookups."""

        try:
            plan = self.session.prepare_creation(
                path,
                name=name,
                ruleset_identifier=ruleset_identifier,
                ruleset_version=ruleset_version,
                planned_rounds=planned_rounds,
                default_bye_spread=default_bye_spread,
                default_forfeit_spread=default_forfeit_spread,
                division_name=division_name,
                players=players,
            )
        except SessionError as exc:
            return None, str(exc)
        return plan, None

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
        preflight: PlayerRegistrationPlan | None = None,
        selected_wespa_ids: dict[int, str] | None = None,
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
                preflight=preflight,
                selected_wespa_ids=selected_wespa_ids,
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


@dataclass(frozen=True, slots=True)
class _CreateSubmission:
    path: str
    name: str
    ruleset_identifier: str
    ruleset_version: str
    planned_rounds: int
    default_bye_spread: int
    default_forfeit_spread: int
    division_name: str
    players: tuple[PlayerEntry, ...]


class CreatePane(VerticalScroll):
    """Basic create-new-tournament form routed through TournamentSession."""

    def __init__(self, *, initial_path: str = "") -> None:
        super().__init__(id="create-pane")
        self._initial_path = initial_path
        self._pending_submission: _CreateSubmission | None = None
        self._pending_plan: PlayerRegistrationPlan | None = None
        self._pending_choices: tuple[AmbiguousPlayerChoice, ...] = ()
        self._pending_selections: dict[int, str] = {}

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
        if self._pending_plan is not None:
            return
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
        submission = _CreateSubmission(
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
        plan, error = _tui_app(self).prepare_create(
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
        if error is not None or plan is None:
            self.show_message(error or "Could not prepare tournament creation.")
            return
        ambiguous = plan.ambiguous_players
        if not ambiguous:
            self._finish_create(submission, plan, {})
            return
        self._pending_submission = submission
        self._pending_plan = plan
        self._pending_choices = ambiguous
        self._pending_selections = {}
        self._prompt_next_choice()

    def _prompt_next_choice(self) -> None:
        if self._pending_plan is None:
            return
        if not self._pending_choices:
            submission = self._pending_submission
            plan = self._pending_plan
            selections = dict(self._pending_selections)
            self._clear_pending()
            if submission is None or plan is None:
                return
            self._finish_create(submission, plan, selections)
            return
        ambiguous = self._pending_choices[0]
        self._pending_choices = self._pending_choices[1:]

        def _chosen(result: str | None) -> None:
            if result is None:
                self._clear_pending()
                self.show_message("Tournament creation cancelled; no file was created.")
                return
            if result:
                self._pending_selections[ambiguous.index] = result
            self._prompt_next_choice()

        _tui_app(self).push_screen(CandidateSelectionScreen(ambiguous), _chosen)

    def _finish_create(
        self,
        submission: _CreateSubmission,
        plan: PlayerRegistrationPlan,
        selections: dict[int, str],
    ) -> None:
        error = _tui_app(self).try_create(
            path=submission.path,
            name=submission.name,
            ruleset_identifier=submission.ruleset_identifier,
            ruleset_version=submission.ruleset_version,
            planned_rounds=submission.planned_rounds,
            default_bye_spread=submission.default_bye_spread,
            default_forfeit_spread=submission.default_forfeit_spread,
            division_name=submission.division_name,
            players=submission.players,
            preflight=plan,
            selected_wespa_ids=selections,
        )
        if error is not None:
            self.show_message(error)

    def _clear_pending(self) -> None:
        self._pending_submission = None
        self._pending_plan = None
        self._pending_choices = ()
        self._pending_selections = {}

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


class AssistantDebugScreen(ModalScreen[None]):
    """Hidden-by-default view of assistant tool calls and structured results."""

    BINDINGS: ClassVar[list[BindingEntry]] = [
        Binding("escape", "close_screen", "Close", priority=True),
        Binding("d", "close_screen", "Close", show=False, priority=True),
    ]

    def __init__(self, *, content: str) -> None:
        super().__init__()
        self._content = content

    def compose(self) -> ComposeResult:
        with Vertical(id="assistant-debug-screen"):
            yield Static(
                "Assistant debug — tool calls and structured results",
                id="assistant-debug-title",
                markup=False,
            )
            yield Static(
                "Latest assistant turn (hidden from the main chat view).",
                id="assistant-debug-subtitle",
                markup=False,
            )
            with VerticalScroll(id="assistant-debug-scroll"):
                yield Static(self._content, id="assistant-debug-content", markup=False)
            yield Static("Press Escape or d to close.", id="assistant-debug-hint", markup=False)
            with Horizontal(classes="button-row"):
                yield Button("Close (Esc)", id="assistant-debug-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "assistant-debug-close":
            event.stop()
            self.action_close_screen()

    def action_close_screen(self) -> None:
        self.dismiss(None)


class CommandMenuScreen(ModalScreen[str | None]):
    """Discoverable command menu for non-chat TUI actions."""

    BINDINGS: ClassVar[list[BindingEntry]] = [
        Binding("escape", "close_menu", "Close", priority=True),
        Binding("m", "close_menu", "Close", show=False, priority=True),
    ]

    _COMMANDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("roster", "1  Roster"),
        ("pairings", "2  Pairings"),
        ("results", "3  Results"),
        ("standings", "4  Standings"),
        ("score_entry", "e  Score entry"),
        ("pending", "v  Pending review"),
        ("refresh", "r  Refresh from snapshot"),
        ("debug", "d  Assistant debug (tool calls / results)"),
        ("artifact", "b  Open configured artifact externally"),
        ("help", "?  Help"),
        ("open_other", "o  Close tournament / open or create another"),
        ("quit", "q  Quit"),
    )

    def compose(self) -> ComposeResult:
        with Vertical(id="command-menu-dialog"):
            yield Static("Commands", id="command-menu-title", markup=False)
            yield Static(
                "Choose a non-chat action. Press Escape to return to chat.",
                id="command-menu-subtitle",
                markup=False,
            )
            yield OptionList(
                *(Option(label, id=command) for command, label in self._COMMANDS),
                id="command-menu-list",
            )
            yield Static(
                "Use Up/Down and Enter to run a command.",
                id="command-menu-hint",
                markup=False,
            )
            with Horizontal(classes="button-row"):
                yield Button("Close (Esc)", id="command-menu-close")

    def on_mount(self) -> None:
        option_list = self.query_one("#command-menu-list", OptionList)
        option_list.focus()
        if option_list.option_count:
            option_list.highlighted = 0

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option.id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "command-menu-close":
            event.stop()
            self.action_close_menu()

    def action_close_menu(self) -> None:
        self.dismiss(None)


class CandidateSelectionScreen(ModalScreen[str | None]):
    """Choose one WESPA candidate for an ambiguous roster entry.

    Returns the selected WESPA id, an empty string to leave the player
    unverified, or ``None`` to cancel tournament creation.
    """

    BINDINGS: ClassVar[list[BindingEntry]] = [
        Binding("escape", "cancel", "Cancel", priority=True),
    ]

    def __init__(self, ambiguous: AmbiguousPlayerChoice) -> None:
        super().__init__()
        self._ambiguous = ambiguous

    def compose(self) -> ComposeResult:
        ambiguous = self._ambiguous
        with Vertical(id="candidate-dialog"):
            yield Static(
                f"Multiple WESPA matches for {ambiguous.name!r}",
                id="candidate-title",
                markup=False,
            )
            yield Static(
                "Pick the correct WESPA player, leave the player unverified, "
                "or cancel tournament creation.",
                id="candidate-subtitle",
                markup=False,
            )
            yield OptionList(
                *(
                    Option(
                        f"{index}. {candidate.label}",
                        id=str(index),
                    )
                    for index, candidate in enumerate(ambiguous.candidates)
                ),
                id="candidate-list",
            )
            yield Static(
                "Use Up/Down and Enter to select; buttons act on the highlighted row.",
                id="candidate-hint",
                markup=False,
            )
            with Horizontal(classes="button-row"):
                yield Button(
                    "Select (Enter)",
                    id="candidate-select-button",
                    variant="primary",
                )
                yield Button("Leave unverified", id="candidate-leave-button")
                yield Button("Cancel", id="candidate-cancel-button")

    def on_mount(self) -> None:
        option_list = self.query_one("#candidate-list", OptionList)
        option_list.focus()
        if option_list.option_count:
            option_list.highlighted = 0

    def _selected_wespa_id(self) -> str | None:
        option_list = self.query_one("#candidate-list", OptionList)
        option = option_list.highlighted_option
        if option is None or option.id is None:
            return None
        try:
            index = int(option.id)
        except ValueError:
            return None
        candidates = self._ambiguous.candidates
        if index < 0 or index >= len(candidates):
            return None
        return candidates[index].wespa_id

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        wespa_id = self._selected_wespa_id()
        if wespa_id is not None:
            self.dismiss(wespa_id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "candidate-select-button":
            wespa_id = self._selected_wespa_id()
            if wespa_id is not None:
                self.dismiss(wespa_id)
        elif event.button.id == "candidate-leave-button":
            self.dismiss("")
        elif event.button.id == "candidate-cancel-button":
            self.action_cancel()

    def action_cancel(self) -> None:
        self.dismiss(None)


class ScoreEntryScreen(ModalScreen[None]):
    """Keyboard-first fast score entry/correction/no-show flow over the controller."""

    BINDINGS: ClassVar[list[BindingEntry]] = [
        Binding("escape", "close_screen", "Close", priority=True),
        Binding("f2", "previous_board", "Prev board", priority=True),
        Binding("f3", "next_board", "Next board", priority=True),
        Binding("pageup", "previous_board", "Prev board", show=False, priority=True),
        Binding("pagedown", "next_board", "Next board", show=False, priority=True),
        Binding("ctrl+n", "toggle_no_show", "No-show", priority=True),
        Binding("ctrl+g", "game_mode", "Game mode", priority=True),
    ]

    def __init__(self, *, initial_board: int | None = None) -> None:
        super().__init__()
        self._initial_board = initial_board
        self._board_number: int | None = None
        self._mode = "unavailable"
        self._no_show_mode = False

    def compose(self) -> ComposeResult:
        with Vertical(id="score-screen"):
            yield Static("Score entry", id="score-title", markup=False)
            yield Static("", id="score-context", markup=False)
            yield Static("", id="score-board", markup=False)
            yield Static("", id="score-current", markup=False)
            with Vertical(id="score-form"):
                with Vertical(id="score-game-fields"):
                    yield Static("", id="score-label-1", classes="field-label", markup=False)
                    yield Input(id="score-input-1")
                    yield Static("", id="score-label-2", classes="field-label", markup=False)
                    yield Input(id="score-input-2")
                with Vertical(id="score-noshow-fields"):
                    yield Static(
                        "",
                        id="noshow-absent-label",
                        classes="field-label",
                        markup=False,
                    )
                    yield Input(id="noshow-absent-input", placeholder="1 or 2")
                    with Horizontal(id="noshow-spread-row"):
                        with Vertical(classes="field-column"):
                            yield Static(
                                "Optional bye spread (blank = default)",
                                id="noshow-bye-label",
                                classes="field-label",
                                markup=False,
                            )
                            yield Input(id="noshow-bye-input", placeholder="default")
                        with Vertical(classes="field-column"):
                            yield Static(
                                "Optional forfeit spread (blank = default)",
                                id="noshow-forfeit-label",
                                classes="field-label",
                                markup=False,
                            )
                            yield Input(id="noshow-forfeit-input", placeholder="default")
                yield Static("", id="score-message", classes="message", markup=False)
                with Horizontal(classes="button-row"):
                    yield Button("Submit (Enter)", id="score-submit-button", variant="primary")
                    yield Button("No-show (Ctrl+N)", id="score-noshow-button")
                    yield Button("Cancel / Close (Esc)", id="score-cancel-button")
            yield Static(
                "Keys: Enter submit/commit and advance | Tab next field | "
                "F2/F3 board | Ctrl+N no-show | Ctrl+G game/correction | Esc close",
                id="score-hint",
                markup=False,
            )

    def on_mount(self) -> None:
        session = _tui_app(self).session
        view = session.score_entry_view()
        board_numbers = {board.board_number for board in view.boards}
        if self._initial_board is not None and self._initial_board in board_numbers:
            self._board_number = self._initial_board
        else:
            self._board_number = session.next_unresolved_board()
        if self._board_number is None and view.boards:
            self._board_number = view.boards[0].board_number
        self._render_board(focus=True)
        if view.message and self._board_number is not None:
            self.show_message(view.message)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "score-submit-button":
            self.submit()
        elif event.button.id == "score-noshow-button":
            self.toggle_no_show()
        elif event.button.id == "score-cancel-button":
            self.action_close_screen()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.submit()

    def _current_board(self) -> ScoreBoard | None:
        if self._board_number is None:
            return None
        return _tui_app(self).session.score_board(self._board_number)

    def _render_board(self, *, focus: bool) -> None:
        session = _tui_app(self).session
        view = session.score_entry_view()
        division = view.division_name or "-"
        if view.round_number is None:
            title_context = f"Division: {division} | no round selected"
        else:
            title_context = (
                f"Division: {division} | Round {view.round_number} "
                f"({view.round_status}) | {view.progress}"
            )
        self.query_one("#score-context", Static).update(title_context)
        board = self._current_board()
        game_fields = self.query_one("#score-game-fields", Vertical)
        no_show_fields = self.query_one("#score-noshow-fields", Vertical)
        if board is None:
            self._mode = "unavailable"
            self.query_one("#score-board", Static).update(
                view.message or "No boards available for score entry."
            )
            self.query_one("#score-current", Static).update("")
            game_fields.display = False
            no_show_fields.display = False
            return
        self.query_one("#score-board", Static).update(
            f"Board {board.board_number}: {board.player_1_label} vs "
            f"{board.player_2_label} [{board.status}]  (F2 / F3 change board)"
        )
        current = f"Current outcome: {board.outcome_text}"
        if board.is_unresolved:
            current += " — unresolved"
        elif board.is_game:
            current += " — correction replaces the recorded scores"
        elif board.is_bye_forfeit:
            current += " — spread correction"
        self.query_one("#score-current", Static).update(current)

        if self._no_show_mode and board.can_record_no_show:
            self._mode = "no_show"
            self.query_one("#noshow-absent-label", Static).update(
                f"Absent player (enter 1 = {board.player_1_label} or 2 = {board.player_2_label})"
            )
            game_fields.display = False
            no_show_fields.display = True
            self.query_one("#noshow-absent-input", Input).value = ""
            self.query_one("#noshow-bye-input", Input).value = ""
            self.query_one("#noshow-forfeit-input", Input).value = ""
            if focus:
                self.query_one("#noshow-absent-input", Input).focus()
            return

        self._no_show_mode = False
        no_show_fields.display = False
        game_fields.display = True
        input_1 = self.query_one("#score-input-1", Input)
        input_2 = self.query_one("#score-input-2", Input)
        label_1 = self.query_one("#score-label-1", Static)
        label_2 = self.query_one("#score-label-2", Static)
        if board.is_game:
            self._mode = "correct_game"
            label_1.update(f"Correct score for {board.player_1_label}")
            label_2.update(f"Correct score for {board.player_2_label}")
            input_1.value = "" if board.score_1 is None else str(board.score_1)
            input_2.value = "" if board.score_2 is None else str(board.score_2)
        elif board.is_bye_forfeit:
            self._mode = "spread"
            bye_label = board.player_1_label
            forfeit_label = board.player_2_label
            if board.bye_player_id == board.player_2_id:
                bye_label = board.player_2_label
                forfeit_label = board.player_1_label
            label_1.update(f"Correct bye spread for {bye_label}")
            label_2.update(f"Correct forfeit spread for {forfeit_label}")
            input_1.value = "" if board.bye_spread is None else str(board.bye_spread)
            input_2.value = "" if board.forfeit_spread is None else str(board.forfeit_spread)
        else:
            self._mode = "game"
            label_1.update(f"{board.player_1_label} score")
            label_2.update(f"{board.player_2_label} score")
            input_1.value = ""
            input_2.value = ""
        if focus:
            input_1.focus()

    def show_message(self, message: str) -> None:
        self.query_one("#score-message", Static).update(message)

    @staticmethod
    def _parse_score(raw: str, label: str) -> int:
        text = raw.strip()
        if not text:
            raise ValueError(f"{label} is required.")
        try:
            return int(text)
        except ValueError:
            raise ValueError(f"{label} must be an integer.") from None

    @staticmethod
    def _parse_optional_spread(raw: str, label: str) -> int | None:
        text = raw.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            raise ValueError(f"{label} must be an integer when provided.") from None

    @staticmethod
    def _parse_absent(board: ScoreBoard, raw: str) -> str:
        text = raw.strip()
        if text == "1":
            return str(board.player_1_id)
        if text == "2":
            return str(board.player_2_id)
        raise ValueError(
            f"Absent player must be 1 ({board.player_1_label}) or 2 ({board.player_2_label})."
        )

    def submit(self) -> None:
        session = _tui_app(self).session
        board = self._current_board()
        if board is None:
            self.show_message("No board selected for score entry.")
            return
        try:
            if self._mode == "game":
                score_1 = self._parse_score(
                    self.query_one("#score-input-1", Input).value,
                    f"{board.player_1_label} score",
                )
                score_2 = self._parse_score(
                    self.query_one("#score-input-2", Input).value,
                    f"{board.player_2_label} score",
                )
                result = session.record_score(board.board_number, score_1, score_2)
                self._handle_success(result.message, board, advance=True)
            elif self._mode == "correct_game":
                score_1 = self._parse_score(
                    self.query_one("#score-input-1", Input).value,
                    f"Correct {board.player_1_label} score",
                )
                score_2 = self._parse_score(
                    self.query_one("#score-input-2", Input).value,
                    f"Correct {board.player_2_label} score",
                )
                result = session.correct_score(board.board_number, score_1, score_2)
                self._handle_success(result.message, board, advance=False)
            elif self._mode == "spread":
                bye_raw = self.query_one("#score-input-1", Input).value
                forfeit_raw = self.query_one("#score-input-2", Input).value
                bye_spread = self._parse_optional_spread(bye_raw, "Bye spread")
                forfeit_spread = self._parse_optional_spread(forfeit_raw, "Forfeit spread")
                if bye_spread is None and forfeit_spread is None:
                    raise ValueError("Enter at least one bye or forfeit spread.")
                result = session.correct_no_show_spread(
                    board.board_number,
                    bye_spread=bye_spread,
                    forfeit_spread=forfeit_spread,
                )
                self._handle_success(result.message, board, advance=False)
            elif self._mode == "no_show":
                absent_id = self._parse_absent(
                    board,
                    self.query_one("#noshow-absent-input", Input).value,
                )
                bye_spread = self._parse_optional_spread(
                    self.query_one("#noshow-bye-input", Input).value,
                    "Bye spread",
                )
                forfeit_spread = self._parse_optional_spread(
                    self.query_one("#noshow-forfeit-input", Input).value,
                    "Forfeit spread",
                )
                result = session.record_no_show(
                    board.board_number,
                    board.player_1_id if absent_id == str(board.player_1_id) else board.player_2_id,
                    bye_spread=bye_spread,
                    forfeit_spread=forfeit_spread,
                )
                self._handle_success(result.message, board, advance=True)
            else:
                self.show_message("This board/round cannot be edited; press Esc to return.")
        except (ValueError, SessionError) as exc:
            self.show_message(str(exc))

    def _handle_success(
        self,
        message: str,
        board: ScoreBoard,
        *,
        advance: bool,
    ) -> None:
        app = _tui_app(self)
        session = app.session
        next_board = (
            session.next_unresolved_board(after_board=board.board_number) if advance else None
        )
        self._no_show_mode = False
        if next_board is not None:
            self._board_number = next_board
            self._render_board(focus=True)
            self.show_message(f"{message} Next: board {next_board}.")
        else:
            self._board_number = board.board_number
            self._render_board(focus=True)
            if advance and session.next_unresolved_board() is None:
                self.show_message(
                    f"{message} All boards resolved; use F2/F3 to review/correct or Esc to return."
                )
            else:
                self.show_message(message)
        app.refresh_shell()

    def _move_board(self, delta: int) -> None:
        session = _tui_app(self).session
        numbers = [board.board_number for board in session.score_entry_view().boards]
        if not numbers:
            self.show_message("No boards available in the selected round.")
            return
        current = self._board_number if self._board_number in numbers else numbers[0]
        index = numbers.index(current)
        target = numbers[(index + delta) % len(numbers)]
        self._board_number = target
        self._no_show_mode = False
        self._render_board(focus=True)
        self.show_message(f"Selected board {target}.")

    def action_previous_board(self) -> None:
        self._move_board(-1)

    def action_next_board(self) -> None:
        self._move_board(1)

    def toggle_no_show(self) -> None:
        board = self._current_board()
        if board is None:
            self.show_message("No board selected for no-show entry.")
            return
        if self._no_show_mode:
            self._no_show_mode = False
            self._render_board(focus=True)
            self.show_message("Game score entry mode.")
            return
        if not board.can_record_no_show:
            self.show_message(
                "No-show entry is only available for an unresolved board in an in-progress round."
            )
            return
        self._no_show_mode = True
        self._render_board(focus=True)
        self.show_message("No-show mode: enter absent player 1 or 2, optional spreads, then Enter.")

    def action_toggle_no_show(self) -> None:
        self.toggle_no_show()

    def action_game_mode(self) -> None:
        board = self._current_board()
        if board is None:
            return
        self._no_show_mode = False
        self._render_board(focus=True)
        self.show_message("Game score / correction entry mode.")

    def action_close_screen(self) -> None:
        self.dismiss(None)


def _review_state_text(review: PendingReviewItem) -> str:
    if review.is_stale:
        return "STALE"
    if review.kind is PendingReviewKind.GROUP:
        statuses = {item.status for item in review.items}
        if "executed" in statuses and (statuses - {"executed"}):
            return "partial"
        if review.items and statuses == {"executed"}:
            return "executed"
        if not review.items:
            return "failures only"
    return "ready"


def _format_failure_lines(
    failure: PendingFailureReview,
    prefix: str = "  ",
) -> list[str]:
    lines = [
        f"{prefix}[{failure.index}] {failure.operation}: {failure.error_name} "
        f"[{failure.category}] — {failure.message}"
    ]
    if failure.field is not None:
        lines.append(f"{prefix}  field: {failure.field}")
    if failure.context:
        context_text = ", ".join(f"{key}={value}" for key, value in failure.context)
        lines.append(f"{prefix}  context: {context_text}")
    for diagnostic in failure.diagnostics:
        lines.append(f"{prefix}  diagnostic: {diagnostic}")
    if failure.arguments:
        args_text = ", ".join(f"{key}={value}" for key, value in failure.arguments)
        lines.append(f"{prefix}  arguments: {args_text}")
    return lines


def _format_review_preview(review: PendingReviewItem) -> str:
    identifier = review.group_id or review.proposal_id or review.review_id
    operations = ", ".join(dict.fromkeys(review.operations)) or review.operation
    base = (
        "empty repository" if review.base_state_version is None else f"v{review.base_state_version}"
    )
    target = "none" if review.target_state_version is None else f"v{review.target_state_version}"
    lines = [
        f"Pending {review.kind.value}: {identifier}",
        f"Operation(s): {operations}",
        f"Description: {review.description}",
        f"Actor: {review.actor_name} [{review.actor_id}] | Source: {review.source}",
        f"Policy: {review.confirmation_policy}",
        f"State: {_review_state_text(review)} | Base: {base} -> Target: {target}",
    ]
    if review.base_tournament_id is not None:
        lines.append(f"Base tournament: {review.base_tournament_id}")
    if review.stale_reason is not None:
        lines.append(f"Stale reason: {review.stale_reason}")
    lines.append("Resolved details:")
    if review.resolved:
        lines.extend(f"  {line}" for line in review.resolved)
    else:
        lines.append("  (none)")
    lines.append("Arguments:")
    if review.arguments:
        lines.extend(f"  {key}: {value}" for key, value in review.arguments)
    else:
        lines.append("  (none)")
    lines.append("Change details:")
    if review.change_details:
        lines.extend(f"  {key}: {value}" for key, value in review.change_details)
    else:
        lines.append("  (none)")
    if review.kind is PendingReviewKind.GROUP:
        lines.append("")
        lines.append(f"Group items ({len(review.items)} accepted):")
        if not review.items:
            lines.append("  (none)")
        for item in review.items:
            item_base = (
                "empty repository"
                if item.base_state_version is None
                else f"v{item.base_state_version}"
            )
            lines.append(f"  [{item.index}] {item.proposal_id} {item.operation} — {item.status}")
            lines.append(
                f"      Actor: {item.actor_name} [{item.actor_id}] | "
                f"Source: {item.source} | Policy: {item.confirmation_policy}"
            )
            lines.append(
                f"      Versions: {item_base} -> v{item.target_state_version} | "
                f"Stale: {'yes' if item.is_stale else 'no'}"
            )
            lines.append(f"      {item.status_message}")
            lines.append(f"      Description: {item.description}")
            for line in item.resolved:
                lines.append(f"      {line}")
            if item.change_details:
                changes = "; ".join(f"{key}={value}" for key, value in item.change_details)
                lines.append(f"      Change details: {changes}")
        if review.failures:
            lines.append("")
            lines.append(f"Failures / clarifications ({len(review.failures)}):")
            for failure in review.failures:
                lines.extend(_format_failure_lines(failure))
    return "\n".join(lines)


def _format_outcome_text(outcome: PendingActionOutcome) -> str:
    identifier = outcome.group_id or outcome.proposal_id or outcome.review_id
    lines = [
        f"{outcome.action.title()} {outcome.kind.value} {identifier}: "
        f"[{outcome.status.value}] {outcome.message}"
    ]
    if outcome.items:
        lines.append("Per-item results:")
        for item in outcome.items:
            lines.append(
                f"  [{item.index}] {item.proposal_id} {item.operation}: "
                f"{item.status} — {item.message}"
            )
    if outcome.failures:
        lines.append(f"Failures / clarifications ({len(outcome.failures)}):")
        for failure in outcome.failures:
            lines.extend(_format_failure_lines(failure))
    return "\n".join(lines)


class PendingReviewScreen(ModalScreen[None]):
    """Keyboard-first pending proposal/group review and confirmation pane."""

    BINDINGS: ClassVar[list[BindingEntry]] = [
        Binding("escape", "close_screen", "Close", priority=True),
        Binding("c", "confirm_selected", "Confirm", priority=True),
        Binding("x", "reject_selected", "Reject", priority=True),
        Binding("a", "confirm_all", "Confirm all", priority=True),
        Binding("z", "reject_all", "Reject all", priority=True),
        Binding("r", "reload_pending", "Refresh", priority=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._reviews: tuple[PendingReviewItem, ...] = ()
        self._selected_index = 0
        self.last_outcome: PendingActionOutcome | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="pending-screen"):
            yield Static("Pending proposals / groups", id="pending-title", markup=False)
            yield Static("", id="pending-subtitle", markup=False)
            yield DataTable(id="pending-list")
            yield Static("", id="pending-empty", markup=False)
            with VerticalScroll(id="pending-preview-scroll"):
                yield Static("", id="pending-preview", markup=False)
            yield Static("", id="pending-result", markup=False)
            with Horizontal(classes="button-row"):
                yield Button("Confirm (c)", id="pending-confirm-button", variant="primary")
                yield Button("Reject (x)", id="pending-reject-button")
                yield Button("Confirm all (a)", id="pending-confirm-all-button")
                yield Button("Reject all (z)", id="pending-reject-all-button")
                yield Button("Refresh (r)", id="pending-refresh-button")
                yield Button("Close (Esc)", id="pending-close-button")

    def on_mount(self) -> None:
        self._load_reviews(select_index=0)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "pending-confirm-button":
            self.confirm_selected()
        elif event.button.id == "pending-reject-button":
            self.reject_selected()
        elif event.button.id == "pending-confirm-all-button":
            self.confirm_all()
        elif event.button.id == "pending-reject-all-button":
            self.reject_all()
        elif event.button.id == "pending-refresh-button":
            self.reload_pending()
        elif event.button.id == "pending-close-button":
            self.action_close_screen()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "pending-list":
            return
        if 0 <= event.cursor_row < len(self._reviews):
            self._selected_index = event.cursor_row
            self._update_preview()

    def _load_reviews(
        self,
        *,
        select_index: int | None = None,
        message: str | None = None,
    ) -> None:
        session = _tui_app(self).session
        reviews = session.pending_reviews()
        self._reviews = reviews
        table = self.query_one("#pending-list", DataTable)
        empty = self.query_one("#pending-empty", Static)
        subtitle = self.query_one("#pending-subtitle", Static)
        subtitle.update(
            f"{len(reviews)} pending item(s) | assistant/provider not required | "
            "no model call on confirm/reject (a/z for all)"
        )
        table.clear(columns=True)
        if reviews:
            table.add_columns(
                "Kind",
                "ID",
                "Operation(s)",
                "Actor",
                "Source",
                "Policy",
                "State",
            )
            for review in reviews:
                identifier = review.group_id or review.proposal_id or review.review_id
                operations = ", ".join(dict.fromkeys(review.operations)) or review.operation
                table.add_row(
                    review.kind.value,
                    identifier,
                    operations,
                    review.actor_name,
                    review.source,
                    review.confirmation_policy,
                    _review_state_text(review),
                    key=review.review_id,
                )
            table.display = True
            empty.update("")
            empty.display = False
            if select_index is None:
                select_index = self._selected_index
            index = min(max(select_index, 0), len(reviews) - 1)
            self._selected_index = index
            table.move_cursor(row=index, column=0, animate=False, scroll=False)
        else:
            table.display = False
            empty.update(
                "No pending proposals or groups. Assistant-created pending work "
                "appears here for explicit confirm/reject."
            )
            empty.display = True
            self._selected_index = 0
        if message is not None:
            self.query_one("#pending-result", Static).update(message)
        self._update_preview()

    def _selected_review(self) -> PendingReviewItem | None:
        if not self._reviews:
            return None
        index = min(max(self._selected_index, 0), len(self._reviews) - 1)
        return self._reviews[index]

    def _update_preview(self) -> None:
        preview = self.query_one("#pending-preview", Static)
        review = self._selected_review()
        if review is None:
            preview.update("No pending review selected.")
            return
        preview.update(_format_review_preview(review))

    def _after_outcome(self, outcome: PendingActionOutcome) -> None:
        self.last_outcome = outcome
        app = _tui_app(self)
        if outcome.hud_focus is not None:
            app.apply_hud_focus(outcome.hud_focus)
        else:
            app.refresh_shell()
        self._load_reviews(
            select_index=self._selected_index,
            message=_format_outcome_text(outcome),
        )

    def _after_bulk_outcome(self, outcome: PendingBulkOutcome) -> None:
        app = _tui_app(self)
        if outcome.hud_focus is not None:
            app.apply_hud_focus(outcome.hud_focus)
        else:
            app.refresh_shell()
        self._load_reviews(
            select_index=self._selected_index,
            message=outcome.message,
        )

    def confirm_all(self) -> None:
        if not self._reviews:
            self.query_one("#pending-result", Static).update(
                "No pending proposals or groups to confirm."
            )
            return
        self._after_bulk_outcome(_tui_app(self).session.confirm_all_pending())

    def reject_all(self) -> None:
        if not self._reviews:
            self.query_one("#pending-result", Static).update(
                "No pending proposals or groups to reject."
            )
            return
        self._after_bulk_outcome(_tui_app(self).session.reject_all_pending())

    def confirm_selected(self) -> None:
        review = self._selected_review()
        if review is None:
            self.query_one("#pending-result", Static).update(
                "No pending proposal or group selected to confirm."
            )
            return
        session = _tui_app(self).session
        if review.kind is PendingReviewKind.PROPOSAL and review.proposal_id is not None:
            outcome = session.confirm_pending_proposal(review.proposal_id)
        elif review.kind is PendingReviewKind.GROUP and review.group_id is not None:
            outcome = session.confirm_pending_group(review.group_id)
        else:
            self.query_one("#pending-result", Static).update(
                "Selected pending review has no confirmable identity."
            )
            return
        self._after_outcome(outcome)

    def reject_selected(self) -> None:
        review = self._selected_review()
        if review is None:
            self.query_one("#pending-result", Static).update(
                "No pending proposal or group selected to reject."
            )
            return
        session = _tui_app(self).session
        if review.kind is PendingReviewKind.PROPOSAL and review.proposal_id is not None:
            outcome = session.reject_pending_proposal(review.proposal_id)
        elif review.kind is PendingReviewKind.GROUP and review.group_id is not None:
            outcome = session.reject_pending_group(review.group_id)
        else:
            self.query_one("#pending-result", Static).update(
                "Selected pending review has no rejectable identity."
            )
            return
        self._after_outcome(outcome)

    def reload_pending(self) -> None:
        session = _tui_app(self).session
        try:
            refresh_result = session.refresh()
        except SessionError as exc:
            self.query_one("#pending-result", Static).update(f"Refresh failed: {exc}")
            return
        _tui_app(self).refresh_shell()
        self._load_reviews(
            select_index=self._selected_index,
            message=refresh_result.message,
        )

    def action_confirm_selected(self) -> None:
        self.confirm_selected()

    def action_reject_selected(self) -> None:
        self.reject_selected()

    def action_confirm_all(self) -> None:
        self.confirm_all()

    def action_reject_all(self) -> None:
        self.reject_all()

    def action_reload_pending(self) -> None:
        self.reload_pending()

    def action_close_screen(self) -> None:
        self.dismiss(None)


class ShellPane(Vertical):
    """Main structured tournament browser pane."""

    def __init__(self) -> None:
        super().__init__(id="shell-pane")
        self._view = "roster"
        self._status = "Ready."
        self._conversation_busy = False
        self._chat_mode = True
        self._focused_board_number: int | None = None

    @property
    def conversation_busy(self) -> bool:
        """Whether a conversation worker is currently running."""

        return self._conversation_busy

    def _update_mode_hint(self) -> None:
        title = self.query_one("#conversation-title", Static)
        if self._chat_mode:
            title.update("Chat mode — type a message (Esc for HUD/commands; m menu)")
        else:
            title.update("Command mode — c chat, m menu, 1-4 views, e scores, v pending")

    def _scroll_conversation_to_end(self) -> None:
        scroll = self.query_one("#conversation-scroll", VerticalScroll)
        scroll.scroll_end(animate=False)

    def compose(self) -> ComposeResult:
        yield Static(id="context-bar", markup=False)
        with Horizontal(id="shell-body"):
            with VerticalScroll(id="sidebar"):
                yield Static("Divisions  ([ / ])", classes="section-title", markup=False)
                yield Static(id="division-list", markup=False)
                yield Static("Rounds  (p / n)", classes="section-title", markup=False)
                yield Static(id="round-info", markup=False)
            with Vertical(id="main-pane"):
                yield Static(id="view-title", markup=False)
                yield Static(id="view-subtitle", markup=False)
                yield DataTable(id="data-table")
                yield Static(id="view-empty", markup=False)
                yield Static(id="standalone-panel", markup=False)
                yield Static(id="provenance-line", markup=False)
        with Vertical(id="assistant-dock"):
            with Horizontal(id="assistant-header"):
                yield Static(
                    "Conversation  (c focus, Enter send)",
                    id="conversation-title",
                    markup=False,
                )
                yield Button("Debug (d)", id="debug-button")
                yield Button("Open artifacts (b)", id="artifact-button")
            yield Static(id="assistant-pane", markup=False)
            with VerticalScroll(id="conversation-scroll"):
                yield Static(id="conversation-log", markup=False)
            yield Static(id="assistant-progress", markup=False)
            yield Static(id="status-area", markup=False)
            yield Input(
                disabled=True,
                placeholder="Assistant unavailable",
                id="assistant-input",
            )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "artifact-button":
            event.stop()
            self.open_artifact()
        elif event.button.id == "debug-button":
            event.stop()
            self.open_debug()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "assistant-input":
            return
        event.stop()
        self.submit_conversation(event.value)

    def focus_conversation(self) -> None:
        session = _tui_app(self).session
        if self._conversation_busy:
            self._set_status("Assistant is busy; wait for the current turn to finish.")
            return
        if not session.conversation_available:
            self._set_status(f"Assistant unavailable: {session.assistant_status}")
            return
        input_widget = self.query_one("#assistant-input", Input)
        if input_widget.disabled:
            self._set_status(f"Assistant unavailable: {session.assistant_status}")
            return
        self._chat_mode = True
        input_widget.focus()
        self._update_mode_hint()

    def leave_chat(self) -> None:
        """Leave chat mode for HUD/command keyboard shortcuts."""

        self._chat_mode = False
        table = self.query_one("#data-table", DataTable)
        if table.display:
            table.focus()
        else:
            self.screen.set_focus(None)
        self._update_mode_hint()

    def focus_primary(self) -> None:
        table = self.query_one("#data-table", DataTable)
        if table.display:
            table.focus()
        else:
            self.query_one("#assistant-input", Input).focus()

    def submit_conversation(self, text: str) -> None:
        if self._conversation_busy:
            self._set_status("Assistant is busy; wait for the current turn to finish.")
            return
        session = _tui_app(self).session
        message = text.strip()
        input_widget = self.query_one("#assistant-input", Input)
        if not message:
            self._set_status("Type a message for the assistant first.")
            return
        if not session.conversation_available:
            input_widget.value = ""
            self._set_status(f"Assistant unavailable: {session.assistant_status}")
            self._render_conversation()
            return
        input_widget.value = ""
        self._conversation_busy = True
        self._status = "Assistant request running (busy)..."
        self._render_conversation()
        self.query_one("#status-area", Static).update(f"Status: {self._status}")
        self.run_worker(
            self._run_conversation_turn(message),
            name="assistant-turn",
            group="assistant",
            exclusive=True,
            exit_on_error=False,
        )

    async def _run_conversation_turn(self, message: str) -> None:
        session = _tui_app(self).session
        failure: str | None = None
        turn: ConversationTurn | None = None
        try:
            turn = await asyncio.to_thread(session.send_conversation_message, message)
        except Exception as exc:
            failure = f"Assistant request failed: {type(exc).__name__}: {exc}"
        self._conversation_busy = False
        if not self.is_mounted:
            return
        if failure is not None:
            self._status = failure
            session.status_note = failure
        elif turn is not None:
            bulk_hint = " or 'approve all' / 'reject all'" if turn.pending_count > 1 else ""
            suffix = (
                f" {turn.pending_count} pending item(s): reply 'approve' or 'reject'"
                f"{bulk_hint} in chat (or open Pending Review with v) without another "
                "model call."
                if turn.pending_count
                else ""
            )
            if turn.generated_artifacts:
                latest = turn.generated_artifacts[-1]
                self._status = (
                    f"Assistant wrote {len(latest.files)} HTML artifact(s) to "
                    f"{latest.output_directory}; press b to open {latest.index}."
                )
                if turn.errors:
                    first = turn.errors[0]
                    self._status += (
                        f" Assistant error [{first.category}] {first.name}: {first.message}"
                    )
            elif turn.errors and not turn.ok:
                first = turn.errors[0]
                self._status = (
                    f"Assistant error [{first.category}] {first.name}: {first.message}; "
                    f"{len(turn.query_artifacts)} structured artifact(s) retained.{suffix}"
                )
            else:
                self._status = (
                    f"Assistant turn complete: {turn.tool_call_count} tool call(s), "
                    f"{len(turn.query_artifacts)} query artifact(s).{suffix}"
                )
            session.status_note = self._status
        if turn is not None and turn.hud_focus is not None:
            self.apply_hud_focus(turn.hud_focus, status=self._status)
        else:
            self._render_conversation()
            self.refresh_from_session(status=self._status)

    def apply_hud_focus(self, focus: HudFocus, *, status: str | None = None) -> None:
        """Select the HUD view/division/round for assistant activity without data writes."""

        session = _tui_app(self).session
        if not session.apply_hud_focus(focus):
            return
        self._view = focus.view
        self._focused_board_number = focus.board_number
        self._render_shell(status=status)
        if focus.view == "pairings" and focus.board_number is not None:
            table = self.query_one("#data-table", DataTable)
            for index in range(table.row_count):
                row = table.get_row_at(index)
                if row and str(row[0]) == str(focus.board_number):
                    table.move_cursor(row=index, animate=False)
                    break
        self._focused_board_number = None

    def open_debug(self) -> None:
        app = _tui_app(self)
        content = _format_conversation_structured(app.session.conversation_turns)
        app.push_screen(AssistantDebugScreen(content=content))

    def open_artifact(self) -> None:
        app = _tui_app(self)
        result = app.session.open_artifact()
        self._set_status(result.message)
        if app.session.is_open:
            self._render_context()

    def _render_context(self) -> None:
        session = _tui_app(self).session
        header = session.header()
        context_lines = [
            f"{header.tournament_name} | status: {header.status} | "
            f"version: {header.state_version} | ruleset: {header.ruleset} | "
            f"planned rounds: {header.planned_rounds}",
            f"File: {header.path} | Division: {header.division_name} "
            f"({header.division_position}) | {header.round_label}",
        ]
        artifact_status = (
            header.artifact_hint
            if header.artifact_hint is not None
            else "not configured (launch with --artifacts PATH)"
        )
        context_lines.append(f"Artifacts: {artifact_status} (press b to open externally)")
        self.query_one("#context-bar", Static).update("\n".join(context_lines))

    def _render_conversation(self) -> None:
        session = _tui_app(self).session
        header = session.header()
        pane_text = f"Assistant: {header.assistant_status}"
        if self._conversation_busy:
            pane_text += "\nBusy: waiting for provider/tool turn..."
        self.query_one("#assistant-pane", Static).update(pane_text)
        input_widget = self.query_one("#assistant-input", Input)
        if self._conversation_busy:
            input_widget.disabled = True
            input_widget.placeholder = "Assistant is thinking (busy)..."
        elif header.assistant_available:
            input_widget.disabled = False
            input_widget.placeholder = "Ask the assistant (Enter sends; memory-only)"
        else:
            input_widget.disabled = True
            input_widget.placeholder = "Assistant unavailable (structured views still work)"
        progress = (
            "Assistant: busy — running provider/tool turn off the UI loop..."
            if self._conversation_busy
            else ""
        )
        progress_widget = self.query_one("#assistant-progress", Static)
        progress_widget.update(progress)
        progress_widget.display = bool(progress)
        self.query_one("#conversation-log", Static).update(
            _format_conversation_log(session.conversation_turns)
        )
        self.call_after_refresh(self._scroll_conversation_to_end)

    def activate(self) -> None:
        session = _tui_app(self).session
        self._status = session.status_note
        self._chat_mode = session.conversation_available
        self._render_shell()
        input_widget = self.query_one("#assistant-input", Input)
        if self._chat_mode and not input_widget.disabled:
            input_widget.focus()
        else:
            table = self.query_one("#data-table", DataTable)
            if table.display:
                table.focus()
        self._update_mode_hint()

    def show_view(self, view: str) -> None:
        if view not in VIEW_NAMES:
            return
        self._view = view
        self._render_shell(status=f"View: {view.title()}")

    def _render_shell(self, *, status: str | None = None) -> None:
        session = _tui_app(self).session
        if status is not None:
            self._status = status
        self._render_context()
        header = session.header()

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

        self._render_conversation()
        self.query_one("#status-area", Static).update(f"Status: {self._status}")

        if self._view == "roster":
            self._render_roster()
        elif self._view == "pairings":
            self._render_pairings()
        elif self._view == "results":
            self._render_results()
        elif self._view == "standings":
            self._render_standings()
        input_widget = self.query_one("#assistant-input", Input)
        if self._chat_mode and not input_widget.disabled and self.app.screen is self.screen:
            input_widget.focus()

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
                ("-" if row.fixed_board_number is None else str(row.fixed_board_number)),
            )
            for row in view.rows
        )
        self._set_table(("No.", "Player", "Details", "Status", "Fixed board"), rows, view.message)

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

    def selected_board_number(self) -> int | None:
        """Return the highlighted board number when the Pairings table is active."""

        if self._view != "pairings":
            return None
        table = self.query_one("#data-table", DataTable)
        if not table.row_count:
            return None
        row = table.get_row_at(table.cursor_row)
        if not row:
            return None
        try:
            return int(str(row[0]))
        except ValueError:
            return None

    def refresh_from_session(self, *, status: str | None = None) -> None:
        """Re-render shell/views from the current controller snapshot."""

        app = _tui_app(self)
        if not app.session.is_open:
            return
        message = app.session.status_note if status is None else status
        self._render_shell(status=message)

    def show_status(self, message: str) -> None:
        """Display a user-facing status message without changing views."""

        self._set_status(message)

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
        Binding("e", "score_entry", "Scores"),
        Binding("s", "score_entry", "Scores", show=False),
        Binding("v", "pending_reviews", "Pending"),
        Binding("c", "focus_conversation", "Chat"),
        Binding("m", "command_menu", "Menu"),
        Binding("d", "assistant_debug", "Debug"),
        Binding("b", "open_artifact", "Artifacts"),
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
        Binding("ctrl+q", "force_quit", "Quit", show=False),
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

    def _typing_in_text_field(self) -> bool:
        focused = self.focused
        return isinstance(focused, (Input, TextArea))

    def _shortcut_allowed(self) -> bool:
        return self._mode == "shell" and not self._typing_in_text_field()

    def action_show_view(self, view: str) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).show_view(view)

    def action_next_division(self) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).next_division()

    def action_previous_division(self) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).previous_division()

    def action_next_round(self) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).next_round()

    def action_previous_round(self) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).previous_round()

    def action_refresh(self) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).refresh_data()

    def action_focus_conversation(self) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).focus_conversation()

    def action_assistant_debug(self) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).open_debug()

    def action_command_menu(self) -> None:
        if self._shortcut_allowed():
            self._tui_app().push_screen(CommandMenuScreen(), self._run_command_menu)

    def _run_command_menu(self, command: str | None) -> None:
        if command is None or not self._shortcut_allowed():
            return
        if command in VIEW_NAMES:
            self.action_show_view(command)
        elif command == "score_entry":
            self.action_score_entry()
        elif command == "pending":
            self.action_pending_reviews()
        elif command == "refresh":
            self.action_refresh()
        elif command == "debug":
            self.action_assistant_debug()
        elif command == "artifact":
            self.action_open_artifact()
        elif command == "help":
            self.action_help()
        elif command == "open_other":
            self.action_open_other()
        elif command == "quit":
            self.action_quit_app()

    def action_open_artifact(self) -> None:
        if self._shortcut_allowed():
            self.query_one(ShellPane).open_artifact()

    def action_score_entry(self) -> None:
        if not self._shortcut_allowed():
            return
        app = self._tui_app()
        shell = self.query_one(ShellPane)
        try:
            view = app.session.score_entry_view()
        except SessionError as exc:
            shell.show_status(str(exc))
            return
        if view.round_number is None:
            shell.show_status(view.message or "No round selected for score entry.")
            return
        initial_board = shell.selected_board_number()

        def _closed(_: None) -> None:
            if app.session.is_open:
                shell.refresh_from_session()

        app.push_screen(ScoreEntryScreen(initial_board=initial_board), callback=_closed)

    def action_pending_reviews(self) -> None:
        if not self._shortcut_allowed():
            return
        app = self._tui_app()
        shell = self.query_one(ShellPane)

        def _closed(_: None) -> None:
            if app.session.is_open:
                shell.refresh_from_session()

        app.push_screen(PendingReviewScreen(), callback=_closed)

    def action_help(self) -> None:
        if self._shortcut_allowed():
            self._tui_app().push_screen(HelpScreen())

    def action_open_other(self) -> None:
        if self._shortcut_allowed():
            session = self._tui_app().session
            if self.query_one(ShellPane).conversation_busy:
                self.query_one(ShellPane).show_status(
                    "Assistant is busy; wait for the current turn to finish before closing."
                )
                return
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
        elif self._mode == "shell" and self._typing_in_text_field():
            self.query_one(ShellPane).leave_chat()

    def action_quit_app(self) -> None:
        if not self._typing_in_text_field():
            self.app.exit()

    def action_force_quit(self) -> None:
        self.app.exit()


def run_tui(
    *,
    path: str | Path | None = None,
    create_new: bool = False,
    artifact_hint: str | Path | None = None,
    artifact_dir: str | Path | None = None,
    assistant: AssistantStatus | None = None,
) -> int:
    """Launch the Textual app and always close the session/repository.

    The default CLI gateway loads BYOK environment configuration through the
    E7.4 loader and stays explicitly disconnected with a clear status when the
    configuration is missing or invalid. Callers/tests may inject a provider-
    independent gateway/status object instead.
    """

    from dornkirk.application.registration import build_default_wespa_directory

    wespa_directory = build_default_wespa_directory()
    gateway: AssistantStatus
    if assistant is not None:
        gateway = assistant
    else:
        from dornkirk.tui.assistant import build_default_assistant_gateway

        gateway = build_default_assistant_gateway(
            wespa_directory=wespa_directory,
            artifact_directory=artifact_dir,
        )
    session = TournamentSession(
        assistant=gateway,
        wespa_directory=wespa_directory,
    )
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
    "PendingReviewScreen",
    "ScoreEntryScreen",
    "ShellPane",
    "run_tui",
]
