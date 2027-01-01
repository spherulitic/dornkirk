"""Controller and Textual tests for E8.3 conversation, artifacts, and acceptance edges."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import cast

import pytest
from rich.text import Text
from textual.containers import VerticalScroll
from textual.pilot import Pilot
from textual.widgets import DataTable, Input, Static

from dornkirk.application import (
    Actor,
    AuditEntry,
    ChangeSource,
    ProposalClient,
    RequestContext,
    TournamentService,
)
from dornkirk.assistant import (
    AssistantSession,
    AssistantTurn,
    CompletionRequest,
    FinishReason,
    Provider,
    ScriptedProvider,
    SessionBounds,
    ToolCall,
)
from dornkirk.domain import Division, Player, Tournament
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tui import (
    ConversationTurn,
    DisconnectedAssistant,
    PendingReviewKind,
    SessionError,
    TournamentSession,
)
from dornkirk.tui.app import (
    AssistantDebugScreen,
    CommandMenuScreen,
    DornkirkRootScreen,
    DornkirkTuiApp,
    PendingReviewScreen,
    ShellPane,
)
from dornkirk.tui.assistant import AssistantSessionGateway, build_default_assistant_gateway
from tests.tui.helpers import (
    create_conversation_fixture,
    create_fast_score_fixture,
    create_main_fixture,
    static_text,
    table_rows,
)

ASSISTANT_CONTEXT = RequestContext(
    Actor("assistant", "Dornkirk Assistant"),
    ChangeSource.ASSISTANT,
)


def _read_state(path: Path) -> tuple[Tournament, tuple[AuditEntry, ...]]:
    with SqliteTournamentRepository.open(path) as repository:
        service = TournamentService(repository)
        return service.get_tournament(), service.audit_history()


def _read_tournament(path: Path) -> Tournament:
    with SqliteTournamentRepository.open(path) as repository:
        return TournamentService(repository).get_tournament()


def _division(tournament: Tournament, name: str = "Open") -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"missing division {name}")


def _player(division: Division, name: str) -> Player:
    for player in division.players:
        if player.details.name == name:
            return player
    raise AssertionError(f"missing player {name!r}")


def _call(call_id: str, name: str, arguments: object = None) -> ToolCall:
    raw = json.dumps({} if arguments is None else arguments, sort_keys=True)
    return ToolCall(call_id, name, raw)


def _tool_turn(*calls: ToolCall, text: str | None = None) -> AssistantTurn:
    return AssistantTurn(
        text=text,
        tool_calls=tuple(calls),
        finish_reason=FinishReason.TOOL_CALLS,
    )


def _final(text: str) -> AssistantTurn:
    return AssistantTurn(text=text, tool_calls=(), finish_reason=FinishReason.STOP)


def _record_call(
    call_id: str,
    division_id: object,
    *,
    board: int,
    score_1: int,
    score_2: int,
    round_number: int = 1,
) -> ToolCall:
    return _call(
        call_id,
        "propose_correct_game_result",
        {
            "division_id": str(division_id),
            "round_number": round_number,
            "board_number": board,
            "score_1": score_1,
            "score_2": score_2,
        },
    )


def _query_call(call_id: str, division_id: object) -> ToolCall:
    return _call(
        call_id,
        "query_get_division_standings",
        {"division_id": str(division_id)},
    )


class _RaisingProvider:
    def __init__(self) -> None:
        self.requests = 0

    def complete(self, request: CompletionRequest) -> AssistantTurn:
        del request
        self.requests += 1
        raise RuntimeError("provider endpoint exploded")


class _MalformedProvider:
    def __init__(self) -> None:
        self.requests = 0

    def complete(self, request: CompletionRequest) -> AssistantTurn:
        del request
        self.requests += 1
        return cast("AssistantTurn", object())


class _BlockingProvider:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.requests: list[CompletionRequest] = []

    def complete(self, request: CompletionRequest) -> AssistantTurn:
        self.requests.append(request)
        self.entered.set()
        if not self.release.wait(timeout=5):
            raise RuntimeError("test provider was not released")
        return _final("Finished after release.")


class _SequenceProvider:
    """Replays turns and can be switched to provider failure afterward."""

    def __init__(self, turns: list[AssistantTurn]) -> None:
        self._turns = list(turns)
        self._index = 0
        self.requests: list[CompletionRequest] = []
        self.fail = False

    def complete(self, request: CompletionRequest) -> AssistantTurn:
        self.requests.append(request)
        if self.fail:
            raise RuntimeError("provider offline after scripted turns")
        if self._index >= len(self._turns):
            raise RuntimeError("scripted provider exhausted")
        turn = self._turns[self._index]
        self._index += 1
        return turn


def _query_provider() -> ScriptedProvider:
    return ScriptedProvider.from_callable(_query_handler)


def _query_handler(request: CompletionRequest) -> AssistantTurn:
    if len(request.messages) <= 2 and request.messages[0].__class__.__name__ == "SystemMessage":
        context = request.metadata.get("context")
        if not isinstance(context, dict):
            raise AssertionError("missing context metadata")
        division_id = context.get("division_id")
        if not isinstance(division_id, str):
            raise AssertionError("missing division scope")
        return _tool_turn(_query_call("standings", division_id))
    return _final("The leader is definitely somebody else.")


async def _press(pilot: Pilot[None], *keys: str) -> None:
    await pilot.press(*keys)
    await pilot.pause()


def _root(app: DornkirkTuiApp) -> DornkirkRootScreen:
    for screen in reversed(app.screen_stack):
        if isinstance(screen, DornkirkRootScreen):
            return screen
    raise AssertionError("root screen missing")


def _shell(app: DornkirkTuiApp) -> ShellPane:
    return _root(app).query_one(ShellPane)


def _text(app: DornkirkTuiApp, selector: str) -> str:
    for screen in reversed(app.screen_stack):
        try:
            return static_text(screen.query_one(selector, Static))
        except Exception:
            continue
    raise AssertionError(f"selector {selector!r} not found")


async def _send_message(
    pilot: Pilot[None],
    app: DornkirkTuiApp,
    shell: ShellPane,
    message: str,
) -> None:
    await _press(pilot, "c")
    input_widget = shell.query_one("#assistant-input", Input)
    assert input_widget.disabled is False
    input_widget.value = message
    await _press(pilot, "enter")
    await app.workers.wait_for_complete()
    await pilot.pause()


async def _debug_text(
    pilot: Pilot[None],
    app: DornkirkTuiApp,
    shell: ShellPane,
) -> str:
    await _press(pilot, "escape")
    await _press(pilot, "d")
    assert isinstance(app.screen, AssistantDebugScreen)
    content = _text(app, "#assistant-debug-content")
    await _press(pilot, "escape")
    return content


def _gateway_session(gateway: AssistantSessionGateway) -> AssistantSession | None:
    return gateway.session


def _session_is_open(session: TournamentSession) -> bool:
    return session.is_open


def _session_turns(session: TournamentSession) -> tuple[ConversationTurn, ...]:
    return session.conversation_turns


def _input_disabled(widget: Input) -> bool:
    return widget.disabled


def _shell_busy(shell: ShellPane) -> bool:
    return shell.conversation_busy


def _pending_ids(app: DornkirkTuiApp) -> list[str]:
    return [
        review.group_id or review.proposal_id or review.review_id
        for review in app.session.pending_reviews()
    ]


# ---------------------------------------------------------------------------
# Controller / gateway tests (no Textual)
# ---------------------------------------------------------------------------


def test_controller_conversation_query_scope_history_reset_and_close(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    gateway = AssistantSessionGateway(provider=_query_provider())
    session = TournamentSession(assistant=gateway)
    try:
        session.open_tournament(path)
        assert session.assistant_available is True
        assert "ScriptedProvider" in session.assistant_status
        assert "memory-only" in session.assistant_status
        assert _gateway_session(gateway) is not None
        bound = _gateway_session(gateway)
        assert bound is not None
        scope = bound.scope
        assert scope.tournament_id == session.tournament.id
        assert scope.division_id == session.tournament.divisions[0].id
        assert scope.round_number == 1

        tournament_before, history_before = _read_state(path)
        turn = session.send_conversation_message("Show the official standings.")
        assert turn.ok
        assert turn.assistant_text == "The leader is definitely somebody else."
        assert len(turn.query_artifacts) == 1
        artifact = turn.query_artifacts[0]
        assert artifact.operation == "get_division_standings"
        assert artifact.tool_name == "query_get_division_standings"
        assert "Alice" in artifact.result_json
        assert '"points_half_units": 0' in artifact.result_json
        assert artifact.full_json
        assert len(session.conversation_turns) == 1
        bound = _gateway_session(gateway)
        assert bound is not None
        assert len(bound.history) > 0
        # Grounded query and prose never mutate tournament state/version/audit.
        assert _read_state(path) == (tournament_before, history_before)
        assert session.tournament == tournament_before

        # Scope follows selection changes; switching with no rounds clears round number.
        assert session.next_division()
        bound = _gateway_session(gateway)
        assert bound is not None
        scope = bound.scope
        assert scope.division_id == session.tournament.divisions[1].id
        assert scope.round_number is None
        assert session.previous_division()
        bound = _gateway_session(gateway)
        assert bound is not None
        scope = bound.scope
        assert scope.round_number == 1

        # Reset clears memory-only history without touching the database.
        session.reset_conversation()
        assert len(_session_turns(session)) == 0
        bound = _gateway_session(gateway)
        assert bound is not None
        assert bound.history == ()
        assert _read_state(path) == (tournament_before, history_before)

        # Switching/open-close creates a fresh session and history scope.
        second_turn = session.send_conversation_message("Standings again?")
        assert second_turn.ok
        assert len(session.conversation_turns) == 1
        first_session = _gateway_session(gateway)
        assert first_session is not None
        session.close()
        assert _gateway_session(gateway) is None
        assert len(_session_turns(session)) == 0

        other_path = tmp_path / "other.db"
        create_main_fixture(other_path)
        session.open_tournament(other_path)
        reopened = _gateway_session(gateway)
        assert reopened is not None
        assert reopened is not first_session
        assert reopened.scope.tournament_id == session.tournament.id
        assert reopened.history == ()
        assert len(_session_turns(session)) == 0
    finally:
        session.close()
    assert not _session_is_open(session)


def test_controller_provider_failure_malformed_disconnected_and_byok_config(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    tournament_before, history_before = _read_state(path)

    raising = _RaisingProvider()
    gateway = AssistantSessionGateway(provider=raising)
    session = TournamentSession(assistant=gateway)
    try:
        session.open_tournament(path)
        failed = session.send_conversation_message("Are you there?")
        assert failed.ok is False
        assert failed.assistant_text is None
        assert failed.errors[0].category == "provider_error"
        assert failed.errors[0].name == "RuntimeError"
        assert len(session.conversation_turns) == 1
        assert _read_state(path) == (tournament_before, history_before)

        malformed_gateway = AssistantSessionGateway(provider=_MalformedProvider())
        malformed_session = TournamentSession(assistant=malformed_gateway)
        malformed_session.open_tournament(path)
        try:
            malformed = malformed_session.send_conversation_message("Malformed response")
            assert malformed.ok is False
            assert malformed.errors[0].category == "malformed_provider_turn"
            assert malformed.query_artifacts == ()
            assert _read_state(path) == (tournament_before, history_before)
        finally:
            malformed_session.close()
    finally:
        session.close()

    disconnected = TournamentSession(assistant=DisconnectedAssistant())
    disconnected.open_tournament(path)
    try:
        assert disconnected.assistant_available is False
        assert "disconnected" in disconnected.assistant_status
        with pytest.raises(SessionError, match="Assistant unavailable"):
            disconnected.send_conversation_message("hello")
        assert disconnected.conversation_turns == ()
    finally:
        disconnected.close()

    # Missing/invalid BYOK config keeps a clear credential-safe disconnected status.
    missing = build_default_assistant_gateway({})
    assert missing.available is False
    assert "disconnected" in missing.status_text.lower()
    assert "DORNKIRK_LLM_BASE_URL" in missing.status_text
    assert "DORNKIRK_LLM_API_KEY" in missing.status_text
    invalid = build_default_assistant_gateway(
        {
            "DORNKIRK_LLM_BASE_URL": "https://api.example.test/v1",
            "DORNKIRK_LLM_MODEL": "model-x",
            "DORNKIRK_LLM_API_KEY": "sk-super-secret-123456",
            "DORNKIRK_LLM_TIMEOUT_SECONDS": "not-a-number",
        }
    )
    assert invalid.available is False
    assert "DORNKIRK_LLM_TIMEOUT_SECONDS" in invalid.status_text
    assert "sk-super-secret-123456" not in invalid.status_text

    configured = build_default_assistant_gateway(
        {
            "DORNKIRK_LLM_BASE_URL": "https://api.example.test/v1",
            "DORNKIRK_LLM_MODEL": "model-x",
            "DORNKIRK_LLM_API_KEY": "sk-super-secret-123456",
        }
    )
    assert configured.available is True
    assert "model-x" in configured.status_text
    assert "openai_compatible" in configured.status_text
    assert "sk-super-secret-123456" not in configured.status_text
    assert "sk-super-secret-123456" not in repr(configured)

    # Injected session factory is supported and receives the shared service/client.
    calls: list[tuple[object, object, object]] = []

    def factory(
        service: TournamentService,
        client: ProposalClient,
        provider: Provider,
        context: RequestContext,
    ) -> AssistantSession:
        calls.append((service, client, context))
        return AssistantSession(
            service,
            client,
            provider,
            context=context,
        )

    factory_gateway = AssistantSessionGateway(
        provider=_query_provider(),
        session_factory=factory,
    )
    factory_session = TournamentSession(assistant=factory_gateway)
    try:
        factory_session.open_tournament(path)
        assert len(calls) == 1
        assert calls[0][0] is factory_session.service
        assert calls[0][1] is factory_session.proposal_client
        assert calls[0][2] == ASSISTANT_CONTEXT
        assert _gateway_session(factory_gateway) is not None
    finally:
        factory_session.close()

    provider_factory_gateway = AssistantSessionGateway(
        provider_factory=lambda: ScriptedProvider([])
    )
    assert provider_factory_gateway.available is True


def test_controller_artifact_opener_valid_missing_no_hint_and_headless_failures(
    tmp_path: Path,
) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    report = run_dir / "report.html"
    report.write_text("<html>report</html>", encoding="utf-8")
    direct_html = tmp_path / "direct.html"
    direct_html.write_text("<html>direct</html>", encoding="utf-8")
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    index_dir = tmp_path / "index-report"
    index_dir.mkdir()
    index_report = index_dir / "index.html"
    index_report.write_text("<html>index</html>", encoding="utf-8")

    opened: list[Path] = []

    def recording_opener(target: Path) -> bool:
        opened.append(target)
        return True

    session = TournamentSession(artifact_opener=recording_opener)
    try:
        session.open_tournament(path)
        assert session.open_artifact().opened is False
        assert "No artifact path configured" in session.open_artifact().message

        session.set_artifact_hint(run_dir)
        result = session.open_artifact()
        assert result.opened is True
        assert result.resolved_path == str(report)
        assert "Opened artifact externally" in result.message
        assert opened[-1] == report

        session.set_artifact_hint(index_dir)
        result = session.open_artifact()
        assert result.opened is True
        assert result.resolved_path == str(index_report)
        assert opened[-1] == index_report

        session.set_artifact_hint(direct_html)
        result = session.open_artifact()
        assert result.opened is True
        assert opened[-1] == direct_html

        session.set_artifact_hint(empty_dir)
        result = session.open_artifact()
        assert result.opened is False
        assert "does not contain report.html" in result.message

        missing = tmp_path / "missing-report.html"
        session.set_artifact_hint(missing)
        result = session.open_artifact()
        assert result.opened is False
        assert "Artifact path not found" in result.message

        # No-opener failure/headless message paths are deterministic with stubs.
        def failing_opener(target: Path) -> bool:
            del target
            return False

        session._artifact_opener = failing_opener
        session.set_artifact_hint(report)
        failed = session.open_artifact()
        assert failed.opened is False
        assert "headless" in failed.message

        def raising_opener(target: Path) -> bool:
            del target
            raise OSError("no display")

        session._artifact_opener = raising_opener
        raised = session.open_artifact()
        assert raised.opened is False
        assert "OSError" in raised.message
        assert "headless" in raised.message
    finally:
        session.close()


def test_controller_assistant_writes_html_artifacts_env_flag_precedence_and_errors(
    tmp_path: Path,
) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)
    env_dir = tmp_path / "from-env"
    explicit_dir = tmp_path / "explicit"
    opened: list[Path] = []

    def recording_opener(target: Path) -> bool:
        opened.append(target)
        return True

    def provider() -> ScriptedProvider:
        return ScriptedProvider(
            [_tool_turn(_call("write", "write_html_artifacts")), _final("Wrote reports.")]
        )

    before = _read_state(path)
    gateway = build_default_assistant_gateway(
        {"DORNKIRK_ARTIFACT_DIR": str(env_dir)},
        provider=provider(),
    )
    session = TournamentSession(
        assistant=gateway,
        artifact_opener=recording_opener,
    )
    try:
        session.open_tournament(path)
        turn = session.send_conversation_message("Write the HTML reports.")
        assert turn.ok
        assert len(turn.generated_artifacts) == 1
        generated = turn.generated_artifacts[0]
        assert generated.output_directory == str(env_dir)
        assert generated.index == str(env_dir / "index.html")
        assert (env_dir / "index.html").is_file()
        assert (env_dir / "pairings-open-01.html").is_file()
        assert (env_dir / "scorecard-open-alice.html").is_file()
        assert session.artifact_hint == env_dir / "index.html"
        assert "HTML artifact" in session.status_note
        assert "press b to open" in session.status_note
        result = session.open_artifact()
        assert result.opened is True
        assert opened[-1] == env_dir / "index.html"
        assert _read_state(path) == before
    finally:
        session.close()

    explicit_gateway = build_default_assistant_gateway(
        {"DORNKIRK_ARTIFACT_DIR": str(tmp_path / "ignored")},
        provider=provider(),
        artifact_directory=explicit_dir,
    )
    explicit_session = TournamentSession(assistant=explicit_gateway)
    try:
        explicit_session.open_tournament(path)
        turn = explicit_session.send_conversation_message("Write the HTML reports.")
        assert turn.ok
        assert turn.generated_artifacts[0].output_directory == str(explicit_dir)
        assert (explicit_dir / "index.html").is_file()
        assert not (tmp_path / "ignored").exists()
        assert _read_state(path) == before
    finally:
        explicit_session.close()

    unconfigured = TournamentSession(
        assistant=build_default_assistant_gateway({}, provider=provider())
    )
    try:
        unconfigured.open_tournament(path)
        turn = unconfigured.send_conversation_message("Write the HTML reports.")
        assert turn.ok is False
        assert turn.generated_artifacts == ()
        assert turn.errors
        assert "not configured" in turn.errors[0].message
        assert _read_state(path) == before
    finally:
        unconfigured.close()


# ---------------------------------------------------------------------------
# Textual interaction tests
# ---------------------------------------------------------------------------


def test_app_assistant_dock_visible_and_full_width_at_compact_size(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)

    async def scenario() -> None:
        gateway = AssistantSessionGateway(provider=_query_provider())
        session = TournamentSession(assistant=gateway)
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            shell = _shell(app)
            input_widget = shell.query_one("#assistant-input", Input)
            log = shell.query_one("#conversation-log", Static)
            scroll = shell.query_one("#conversation-scroll", VerticalScroll)
            region = input_widget.region
            assert not _input_disabled(input_widget)
            assert region.x == 1
            assert region.width == app.size.width - 2
            assert region.y + region.height <= app.size.height
            assert scroll.region.x == 1
            assert scroll.region.width == region.width
            assert scroll.region.height >= 4
            assert log.region.height >= 1
            assert log.region.y < region.y
            # Chat mode is the default; structured tool-call details are hidden.
            assert app.focused is input_widget
            assert "Chat mode" in static_text(shell.query_one("#conversation-title", Static))
            assert not list(shell.query("#assistant-artifacts"))
            await _press(pilot, "escape")
            assert app.focused is not input_widget
            assert "Command mode" in static_text(shell.query_one("#conversation-title", Static))
            await _press(pilot, "d")
            assert isinstance(app.screen, AssistantDebugScreen)
            await _press(pilot, "escape")

            await _press(pilot, "c")
            assert app.focused is input_widget
            await pilot.press("h", "e", "l", "l", "o")
            await pilot.pause()
            assert input_widget.value == "hello"

    asyncio.run(scenario())


def test_app_conversation_query_artifacts_and_shortcuts_ignored_while_typing(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    tournament = _read_tournament(path)
    open_division = _division(tournament)
    with SqliteTournamentRepository.open(path) as repository:
        engine_rows = TournamentService(repository).get_division_standings(open_division.id).rows
    opened: list[Path] = []

    def recording_opener(target: Path) -> bool:
        opened.append(target)
        return True

    async def scenario() -> None:
        gateway = AssistantSessionGateway(provider=_query_provider())
        session = TournamentSession(
            assistant=gateway,
            artifact_opener=recording_opener,
        )
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            assert session.assistant_available is True
            assert not _input_disabled(shell.query_one("#assistant-input", Input))
            version_before = session.tournament.state_version
            audit_before = session.service.audit_history()

            await _send_message(pilot, app, shell, "Show the official standings.")
            log_widget = shell.query_one("#conversation-log", Static)
            log = static_text(log_widget)
            assert "You: Show the official standings." in log
            assert "Assistant: The leader is definitely somebody else." in log
            content = log_widget.content
            assert isinstance(content, Text)
            user_spans = [span for span in content.spans if "blue" in str(span.style)]
            assert user_spans
            span = user_spans[0]
            assert content.plain[span.start : span.end] == "You: Show the official standings."
            artifacts = await _debug_text(pilot, app, shell)
            assert "get_division_standings" in artifacts
            assert "query_get_division_standings" in artifacts
            assert "Alice" in artifacts
            assert '"rank": 1' in artifacts
            for row in engine_rows:
                assert row.player_name in artifacts
                assert str(row.points) in artifacts
            assert session.tournament.state_version == version_before
            assert session.service.audit_history() == audit_before

            # Focused conversation input: single-key global shortcuts must not fire.
            await _press(pilot, "escape")
            await _press(pilot, "c")
            input_widget = shell.query_one("#assistant-input", Input)
            assert app.focused is input_widget
            view_before = static_text(shell.query_one("#view-title", Static))
            round_before = session.selected_round_number
            division_before = session.selected_division_name
            for key in ("2", "3", "4", "r", "e", "s", "v", "p", "n", "[", "]", "b", "q", "?"):
                await pilot.press(key)
            await pilot.pause()
            assert _session_is_open(app.session)
            assert isinstance(app.screen, DornkirkRootScreen)
            assert static_text(shell.query_one("#view-title", Static)) == view_before
            assert session.selected_round_number == round_before
            assert session.selected_division_name == division_before
            assert opened == []
            assert input_widget.value != ""
            await _press(pilot, "escape")
            assert app.focused is not input_widget
            await _press(pilot, "2")
            assert static_text(shell.query_one("#view-title", Static)) == "Pairings"
            await _press(pilot, "4")
            assert static_text(shell.query_one("#view-title", Static)) == "Standings"

    asyncio.run(scenario())


def test_app_conversation_busy_worker_provider_failure_and_malformed(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)

    async def scenario() -> None:
        blocking = _BlockingProvider()
        gateway = AssistantSessionGateway(provider=blocking)
        session = TournamentSession(assistant=gateway)
        version_before = None
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            version_before = session.tournament.state_version
            audit_before = session.service.audit_history()
            await _press(pilot, "c")
            input_widget = shell.query_one("#assistant-input", Input)
            input_widget.value = "Please wait for provider"
            await _press(pilot, "enter")
            assert _shell_busy(shell)
            assert _input_disabled(input_widget)
            assert "busy" in static_text(shell.query_one("#assistant-progress", Static)).lower()
            assert "busy" in static_text(shell.query_one("#assistant-pane", Static)).lower()
            assert blocking.entered.wait(timeout=2)
            assert len(blocking.requests) == 1
            # A second submission while busy does not start another request.
            shell.submit_conversation("ignored while busy")
            assert len(blocking.requests) == 1
            assert _shell_busy(shell)
            # The UI loop remains responsive while the provider thread is blocked.
            await _press(pilot, "escape")
            await _press(pilot, "2")
            assert static_text(shell.query_one("#view-title", Static)) == "Pairings"
            blocking.release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not _shell_busy(shell)
            assert not _input_disabled(input_widget)
            assert "Finished after release." in static_text(
                shell.query_one("#conversation-log", Static)
            )
            assert "Assistant turn complete" in static_text(shell.query_one("#status-area", Static))
            assert session.tournament.state_version == version_before
            assert session.service.audit_history() == audit_before

            # Provider exception is shown safely and re-enables input.
            raising = _RaisingProvider()
            fail_gateway = AssistantSessionGateway(provider=raising)
            fail_session = TournamentSession(assistant=fail_gateway)
            fail_app = DornkirkTuiApp(session=fail_session, startup_path=path)
            async with fail_app.run_test() as fail_pilot:
                await fail_pilot.pause()
                fail_shell = _shell(fail_app)
                await _send_message(fail_pilot, fail_app, fail_shell, "Trigger failure")
                assert fail_session.conversation_turns[-1].ok is False
                assert fail_session.conversation_turns[-1].errors[0].category == "provider_error"
                assert "provider_error" in await _debug_text(fail_pilot, fail_app, fail_shell)
                assert "provider endpoint exploded" in static_text(
                    fail_shell.query_one("#status-area", Static)
                )
                assert not _input_disabled(fail_shell.query_one("#assistant-input", Input))
                assert fail_session.assistant_available is True

            malformed = _MalformedProvider()
            malformed_session = TournamentSession(
                assistant=AssistantSessionGateway(provider=malformed)
            )
            malformed_app = DornkirkTuiApp(session=malformed_session, startup_path=path)
            async with malformed_app.run_test() as malformed_pilot:
                await malformed_pilot.pause()
                malformed_shell = _shell(malformed_app)
                await _send_message(
                    malformed_pilot,
                    malformed_app,
                    malformed_shell,
                    "Malformed response",
                )
                turn = malformed_session.conversation_turns[-1]
                assert turn.ok is False
                assert turn.errors[0].category == "malformed_provider_turn"
                assert "MalformedProviderTurnError" in await _debug_text(
                    malformed_pilot, malformed_app, malformed_shell
                )
                assert not _input_disabled(malformed_shell.query_one("#assistant-input", Input))

    asyncio.run(scenario())


def test_app_conversation_pending_confirm_reject_no_provider_calls_and_refresh(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    _record_initial_outcomes(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    turns = [
        _tool_turn(_record_call("record-1", division.id, board=1, score_1=450, score_2=380)),
        _final("Prepared a pending result for board 1; confirm externally."),
        _tool_turn(_record_call("record-2", division.id, board=2, score_1=410, score_2=350)),
        _final("Prepared a pending result for board 2; reject or confirm."),
    ]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        gateway = AssistantSessionGateway(provider=provider)
        session = TournamentSession(assistant=gateway)
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            version_before = session.tournament.state_version
            audit_before = session.service.audit_history()
            await _send_message(pilot, app, shell, "Record board 1 as 450-380.")
            assert len(provider.requests) == 2
            assert session.tournament.state_version == version_before
            assert session.service.audit_history() == audit_before
            structured = await _debug_text(pilot, app, shell)
            assert "pending" in structured.lower()
            reviews = session.pending_reviews()
            assert len(reviews) == 1
            assert reviews[0].kind is PendingReviewKind.PROPOSAL
            assert reviews[0].source == "assistant"
            first_proposal_id = reviews[0].proposal_id
            assert first_proposal_id is not None
            assert first_proposal_id in structured
            assert "press v" in static_text(shell.query_one("#conversation-log", Static))

            requests_after_turn = len(provider.requests)
            await _press(pilot, "escape")
            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            preview = _text(app, "#pending-preview")
            assert "Board 1: 1 Alice vs 2 Bob" in preview
            assert "Score: 450 - 380" in preview
            assert "Source: assistant" in preview
            assert "Action" not in preview
            await _press(pilot, "c")
            assert "Confirmed proposal" in _text(app, "#pending-result")
            assert len(provider.requests) == requests_after_turn
            assert session.tournament.state_version == version_before + 1
            entry = session.service.audit_history()[-1]
            assert entry.actor == Actor("assistant", "Dornkirk Assistant")
            assert entry.source is ChangeSource.ASSISTANT
            assert entry.details_dict()["proposal_id"] == first_proposal_id
            assert f"version: {version_before + 1}" in _text(app, "#context-bar")
            await _press(pilot, "escape")
            assert f"version: {version_before + 1}" in _text(app, "#context-bar")
            assert _text(app, "#view-title") == "Pairings"
            assert session.selected_round_number == 1

            # Second proposal is rejected via UI; no state/version/audit or model call.
            version_before_reject = session.tournament.state_version
            audit_before_reject = session.service.audit_history()
            await _send_message(pilot, app, shell, "Record board 2 as 410-350.")
            assert len(provider.requests) == requests_after_turn + 2
            requests_before_reject = len(provider.requests)
            second_proposal_id = session.pending_reviews()[0].proposal_id
            assert second_proposal_id is not None
            assert second_proposal_id != first_proposal_id
            await _press(pilot, "escape")
            await _press(pilot, "v")
            preview = _text(app, "#pending-preview")
            assert "Board 2: 3 Cara vs 4 Dan" in preview
            await _press(pilot, "x")
            assert "Rejected proposal" in _text(app, "#pending-result")
            assert "no state, version, or audit changes" in _text(app, "#pending-result")
            assert len(provider.requests) == requests_before_reject
            assert session.tournament.state_version == version_before_reject
            assert session.service.audit_history() == audit_before_reject
            assert session.pending_reviews() == ()
            assert _pending_ids(app) == []
            await _press(pilot, "escape")

            # Provider becomes unavailable; structured views and scoring still work.
            provider.fail = True
            await _send_message(pilot, app, shell, "Are you still there?")
            assert session.conversation_turns[-1].errors[0].category == "provider_error"
            assert "provider offline" in static_text(shell.query_one("#status-area", Static))
            await _press(pilot, "escape")
            await _press(pilot, "4")
            assert static_text(shell.query_one("#view-title", Static)) == "Standings"
            rows = table_rows(shell.query_one("#data-table", DataTable))
            assert rows
            await _press(pilot, "2")
            await _press(pilot, "e")
            assert app.screen.__class__.__name__ == "ScoreEntryScreen"
            await _press(pilot, "escape")

    asyncio.run(scenario())


def test_app_conversation_group_conflict_clarification_confirms_independently(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    _record_initial_outcomes(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    turns = [
        _tool_turn(
            _record_call("valid-1", division.id, board=1, score_1=410, score_2=350),
            _record_call("valid-2", division.id, board=2, score_1=420, score_2=300),
            _record_call("conflict-a", division.id, board=3, score_1=300, score_2=250),
            _record_call("conflict-b", division.id, board=3, score_1=250, score_2=300),
            _call("ambiguous", "resolve_player", {"name": "Alice"}),
        ),
        _final("Prepared valid group items; board 3 conflict and Alice need clarification."),
    ]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        gateway = AssistantSessionGateway(provider=provider)
        session = TournamentSession(assistant=gateway)
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            version_before = session.tournament.state_version
            audit_before = session.service.audit_history()
            await _send_message(
                pilot,
                app,
                shell,
                "Record boards 1 and 2; board 3 and Alice are ambiguous.",
            )
            assert len(provider.requests) == 2
            turn = session.conversation_turns[-1]
            assert turn.ok is False
            assert turn.pending_count == 1
            assert len(turn.pending_groups) == 1
            assert turn.pending_proposals == ()
            group_note = turn.pending_groups[0]
            group_id = group_note.identifier
            assert group_note.item_count == 2
            group_proposal_ids = group_note.proposal_ids
            assert len(turn.clarifications) == 2
            kinds = {item.kind for item in turn.clarifications}
            assert "ambiguous_reference" in kinds
            assert "same_board_conflict" in kinds
            ambiguous = next(
                item for item in turn.clarifications if item.kind == "ambiguous_reference"
            )
            assert "Intermediate" in ambiguous.full_json
            assert "Open" in ambiguous.full_json
            conflict = next(
                item for item in turn.clarifications if item.kind == "same_board_conflict"
            )
            assert "board 3" in conflict.message.lower()
            structured = await _debug_text(pilot, app, shell)
            assert "ambiguous_reference" in structured
            assert "same_board_conflict" in structured
            assert "Intermediate" in structured
            assert "Cara" in structured or "candidates" in structured
            assert session.tournament.state_version == version_before
            assert session.service.audit_history() == audit_before

            reviews = session.pending_reviews()
            assert len(reviews) == 1
            assert reviews[0].kind is PendingReviewKind.GROUP
            assert reviews[0].group_id == group_id
            assert len(reviews[0].items) == 2
            assert tuple(item.proposal_id for item in reviews[0].items) == group_proposal_ids
            # No invalid pending proposal was created for conflicting board 3.
            all_review_text = " ".join(line for item in reviews for line in item.resolved)
            assert "Board 1" in all_review_text
            assert "Board 2" in all_review_text
            assert "Board 3" not in all_review_text

            requests_before_confirm = len(provider.requests)
            await _press(pilot, "escape")
            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            preview = _text(app, "#pending-preview")
            assert f"Pending group: {group_id}" in preview
            assert "Group items (2 accepted)" in preview
            assert "Board 1: 1 Alice vs 2 Bob" in preview
            assert "Board 2: 3 Cara vs 4 Dan" in preview
            assert "Board 3" not in preview
            await _press(pilot, "c")
            result = _text(app, "#pending-result")
            assert "2 executed" in result
            assert len(provider.requests) == requests_before_confirm
            assert session.tournament.state_version == version_before + 2
            entries = session.service.audit_history()[-2:]
            assert [entry.source for entry in entries] == [
                ChangeSource.ASSISTANT,
                ChangeSource.ASSISTANT,
            ]
            assert tuple(entry.details_dict()["proposal_id"] for entry in entries) == (
                group_proposal_ids
            )
            assert [entry.details_dict()["group_id"] for entry in entries] == [
                group_id,
                group_id,
            ]
            assert [entry.details_dict()["group_item_index"] for entry in entries] == [0, 1]
            printed = session.pairings_view()
            assert printed.round_number == 1
            assert printed.boards[0].status == "recorded"
            assert printed.boards[1].status == "recorded"
            assert printed.boards[2].status == "unresolved"
            await _press(pilot, "escape")

    asyncio.run(scenario())


def test_app_generate_next_round_group_and_score_after(tmp_path: Path) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    turns = [
        _tool_turn(
            _call(
                "create-round",
                "create_round",
                {"division_id": str(division.id), "round_number": 2},
            ),
            _call(
                "pair-round",
                "pair_round",
                {
                    "division_id": str(division.id),
                    "round_number": 2,
                    "strategy": {"identifier": "seeded_random", "version": "1"},
                    "options": {"kind": "seeded_random"},
                    "seed": 7,
                },
            ),
            _call(
                "start-round",
                "propose_start_round",
                {"division_id": str(division.id), "round_number": 2},
            ),
        ),
        _final("Round 2 created and paired; starting the round is pending approval."),
    ]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        session = TournamentSession(assistant=AssistantSessionGateway(provider=provider))
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            version_before = session.tournament.state_version
            await _send_message(pilot, app, shell, "Generate and start round 2.")
            round_two = session.tournament.divisions[0].rounds[-1]
            assert round_two.number == 2
            assert round_two.pairing_provenance is not None
            assert round_two.pairing_provenance.strategy_identifier == "seeded_random"
            assert session.tournament.state_version == version_before + 2
            reviews = session.pending_reviews()
            assert len(reviews) == 1
            assert reviews[0].operations == ("start_round",)
            requests_before_confirm = len(provider.requests)
            await _press(pilot, "escape")
            await _press(pilot, "v")
            preview = _text(app, "#pending-preview")
            assert "Pairing provenance" not in preview
            assert "start_round" in preview
            await _press(pilot, "c")
            result = _text(app, "#pending-result")
            assert "start_round" in result
            assert "Confirmed proposal" in result
            assert len(provider.requests) == requests_before_confirm
            await _press(pilot, "escape")
            assert session.tournament.state_version == version_before + 3
            round_two = session.tournament.divisions[0].rounds[-1]
            assert round_two.number == 2
            assert round_two.status.value == "in_progress"
            assert len(round_two.boards) == 3
            assert round_two.pairing_provenance is not None
            assert round_two.pairing_provenance.strategy_identifier == "seeded_random"

            # Navigate to the generated round and score it through fast entry.
            await _press(pilot, "n")
            assert session.selected_round_number == 2
            await _press(pilot, "2")
            assert "Round 2 (in_progress)" in static_text(shell.query_one("#view-subtitle", Static))
            await _press(pilot, "e")
            score_screen = app.screen
            score_inputs = score_screen.query(Input)
            inputs = list(score_inputs)
            assert len(inputs) >= 2
            inputs[0].value = "400"
            inputs[1].value = "350"
            await _press(pilot, "enter")
            assert "Next: board 2" in _text(app, "#score-message")
            assert session.tournament.state_version == version_before + 4
            assert session.service.audit_history()[-1].source is ChangeSource.HUMAN
            await _press(pilot, "escape")

    asyncio.run(scenario())


def test_app_pending_group_accepts_swiss_options_and_as_of_round(tmp_path: Path) -> None:
    path = tmp_path / "conversation-swiss.db"
    create_conversation_fixture(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    turns = [
        _tool_turn(
            _call(
                "create-round",
                "create_round",
                {"division_id": str(division.id), "round_number": 2},
            ),
            _call(
                "pair-round",
                "pair_round",
                {
                    "division_id": str(division.id),
                    "round_number": 2,
                    "strategy": {"identifier": "swiss", "version": "1"},
                    "options": {"kind": "swiss", "allowed_repeats": 1},
                    "seed": 11,
                    "as_of_round": 1,
                },
            ),
        ),
        _final("Round 2 created and paired with Swiss options immediately."),
    ]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        session = TournamentSession(assistant=AssistantSessionGateway(provider=provider))
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            version_before = session.tournament.state_version
            await _send_message(pilot, app, shell, "Generate round 2 with Swiss using round 1.")
            assert session.pending_reviews() == ()
            assert session.tournament.state_version == version_before + 2
            round_two = session.tournament.divisions[0].rounds[-1]
            assert round_two.number == 2
            assert round_two.pairing_provenance is not None
            assert round_two.pairing_provenance.strategy_identifier == "swiss"
            payload = json.loads(round_two.pairing_provenance.input_snapshot)
            assert payload["as_of_round"] == 1
            assert payload["options"] == {"kind": "swiss", "allowed_repeats": 1}
            details = session.service.audit_history()[-1].details_dict()
            assert details["as_of_round"] == 1
            assert json.loads(cast(str, details["trace"]))

    asyncio.run(scenario())


def test_app_artifact_action_directory_file_missing_and_failure(
    tmp_path: Path,
) -> None:
    path = tmp_path / "main.db"
    create_main_fixture(path)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    report = run_dir / "report.html"
    report.write_text("<html>report</html>", encoding="utf-8")
    direct = tmp_path / "direct.html"
    direct.write_text("<html>direct</html>", encoding="utf-8")
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()

    async def scenario() -> None:
        opened: list[Path] = []

        def opener(target: Path) -> bool:
            opened.append(target)
            return True

        session = TournamentSession(artifact_opener=opener)
        app = DornkirkTuiApp(
            session=session,
            startup_path=path,
            artifact_hint=run_dir,
        )
        async with app.run_test() as pilot:
            await pilot.pause()
            _shell(app)
            assert "press b to open externally" in _text(app, "#context-bar")
            await _press(pilot, "escape")
            await _press(pilot, "b")
            assert opened == [report]
            assert "Opened artifact externally" in _text(app, "#status-area")

            # Visible button triggers the same game-free opener boundary.
            await pilot.click("#artifact-button")
            await pilot.pause()
            assert opened == [report, report]

            session.set_artifact_hint(direct)
            await _press(pilot, "escape")
            await _press(pilot, "b")
            assert opened[-1] == direct
            assert direct in Path(opened[-1]).parents or opened[-1] == direct

            session.set_artifact_hint(empty_dir)
            await _press(pilot, "escape")
            await _press(pilot, "b")
            assert "does not contain report.html" in _text(app, "#status-area")
            assert len(opened) == 3

            session.set_artifact_hint(tmp_path / "missing.html")
            await _press(pilot, "escape")
            await _press(pilot, "b")
            assert "Artifact path not found" in _text(app, "#status-area")

            session.set_artifact_hint(report)

            def failing_opener(target: Path) -> bool:
                del target
                return False

            session._artifact_opener = failing_opener
            await _press(pilot, "escape")
            await _press(pilot, "b")
            status = _text(app, "#status-area")
            assert "Could not open artifact" in status
            assert "headless" in status

        no_hint = TournamentSession(
            artifact_opener=lambda target: (_ for _ in ()).throw(
                AssertionError(f"must not open {target}")
            )
        )
        no_hint_app = DornkirkTuiApp(session=no_hint, startup_path=path)
        async with no_hint_app.run_test() as pilot:
            await pilot.pause()
            await _press(pilot, "escape")
            await _press(pilot, "b")
            assert "No artifact path configured" in _text(no_hint_app, "#status-area")

        missing = TournamentSession(artifact_opener=opener)
        missing_app = DornkirkTuiApp(
            session=missing,
            startup_path=path,
            artifact_hint=tmp_path / "absent-report.html",
        )
        async with missing_app.run_test() as pilot:
            await pilot.pause()
            await _press(pilot, "escape")
            await _press(pilot, "b")
            assert "Artifact path not found" in _text(missing_app, "#status-area")
            assert opened == [report, report, direct]

    asyncio.run(scenario())


def test_help_documents_conversation_and_artifact_shortcuts(tmp_path: Path) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            await _press(pilot, "?")
            help_text = static_text(app.screen.query_one("#help-text", Static))
            assert "Conversation (default mode; c focuses the input; Enter sends)" in help_text
            assert "b        Open the configured artifact path" in help_text
            assert "E8.3" not in help_text
            assert "conversation arrives" not in help_text.lower()
            assert "DORNKIRK_LLM_API_KEY" in help_text
            assert "--artifact-dir" in help_text
            assert "DORNKIRK_ARTIFACT_DIR" in help_text
            await _press(pilot, "escape")

    asyncio.run(scenario())


def test_app_default_chat_query_focus_hud_command_menu_and_preserved_focus(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    turns = [
        _tool_turn(
            _call(
                "round-1",
                "query_get_round",
                {"division_id": str(division.id), "round_number": 1},
            )
        ),
        _final("Here are the pairings for round 1."),
        _tool_turn(
            _call(
                "focus-standings",
                "focus_hud",
                {"view": "standings", "division_id": str(division.id)},
            )
        ),
        _final("Showing the standings."),
    ]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        session = TournamentSession(
            assistant=AssistantSessionGateway(provider=provider),
        )
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            input_widget = shell.query_one("#assistant-input", Input)
            assert app.focused is input_widget
            version_before = session.tournament.state_version
            audit_before = session.service.audit_history()
            assert static_text(shell.query_one("#view-title", Static)) == "Roster"

            await _send_message(pilot, app, shell, "Show me pairings for round 1.")
            assert static_text(shell.query_one("#view-title", Static)) == "Pairings"
            assert session.selected_round_number == 1
            assert session.tournament.state_version == version_before
            assert session.service.audit_history() == audit_before
            assert app.focused is input_widget

            await _send_message(pilot, app, shell, "Show me the standings.")
            assert static_text(shell.query_one("#view-title", Static)) == "Standings"
            assert session.selected_round_number == 1
            assert session.tournament.state_version == version_before
            assert session.service.audit_history() == audit_before
            assert app.focused is input_widget

            # Escape leaves chat mode; the command menu exposes non-chat actions.
            await _press(pilot, "escape")
            assert app.focused is not input_widget
            await _press(pilot, "m")
            assert isinstance(app.screen, CommandMenuScreen)
            await _press(pilot, "enter")
            assert isinstance(app.screen, DornkirkRootScreen)
            assert static_text(shell.query_one("#view-title", Static)) == "Roster"

    asyncio.run(scenario())


def test_app_chat_auto_scrolls_to_newest_message(tmp_path: Path) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    turns = [_final(f"Assistant response {index}.") for index in range(8)]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        session = TournamentSession(
            assistant=AssistantSessionGateway(provider=provider),
        )
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.pause()
            shell = _shell(app)
            for index in range(8):
                await _send_message(pilot, app, shell, f"Message {index}")
            scroll = shell.query_one("#conversation-scroll", VerticalScroll)
            assert scroll.max_scroll_y > 0
            assert scroll.scroll_y >= scroll.max_scroll_y - 1
            log = static_text(shell.query_one("#conversation-log", Static))
            assert "Message 7" in log
            assert "Assistant response 7." in log

    asyncio.run(scenario())


def _record_initial_outcomes(path: Path) -> None:
    human = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
    with SqliteTournamentRepository.open(path) as repository:
        service = TournamentService(repository)
        tournament = service.get_tournament()
        division = _division(tournament)
        service.record_game_result(division.id, 1, 1, 450, 380, context=human)
        service.record_game_result(division.id, 1, 2, 410, 390, context=human)


def test_app_chat_approval_and_rejection_without_provider_call(tmp_path: Path) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    _record_initial_outcomes(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    warnings_turn = _call(
        "correct-board-1",
        "propose_correct_game_result",
        {
            "division_id": str(division.id),
            "round_number": 1,
            "board_number": 1,
            "score_1": 460,
            "score_2": 390,
        },
    )
    rejection_turn = _call(
        "correct-board-1-again",
        "propose_correct_game_result",
        {
            "division_id": str(division.id),
            "round_number": 1,
            "board_number": 1,
            "score_1": 470,
            "score_2": 350,
        },
    )
    turns = [
        _tool_turn(warnings_turn),
        _final("Approval needed: correct board 1 to 460-390. Reply approve or reject."),
        _tool_turn(rejection_turn),
        _final("Approval needed: correct board 1 to 470-350. Reply approve or reject."),
    ]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        session = TournamentSession(
            assistant=AssistantSessionGateway(provider=provider),
        )
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            input_widget = shell.query_one("#assistant-input", Input)

            await _send_message(pilot, app, shell, "Correct board 1 to 460-390.")
            assert len(provider.requests) == 2
            assert len(session.pending_reviews()) == 1
            log = static_text(shell.query_one("#conversation-log", Static))
            assert "Approval needed: reply 'approve' or 'reject' in chat" in log
            version_before = session.tournament.state_version
            audit_before = session.service.audit_history()
            requests_before = len(provider.requests)
            await _send_message(pilot, app, shell, "approve")
            assert len(provider.requests) == requests_before
            assert session.tournament.state_version == version_before + 1
            board_one = session.score_board(1)
            assert board_one is not None
            assert (board_one.score_1, board_one.score_2) == (460, 390)
            assert session.service.audit_history()[-1].operation == "result.game.correct"
            assert session.service.audit_history()[-1].source is ChangeSource.ASSISTANT
            assert session.pending_reviews() == ()
            assert static_text(shell.query_one("#view-title", Static)) == "Pairings"
            assert app.focused is input_widget
            local_turn = session.conversation_turns[-1]
            assert local_turn.user_message == "approve"
            assert local_turn.assistant_text is not None
            assert "Confirmed proposal" in local_turn.assistant_text

            await _send_message(pilot, app, shell, "Correct board 1 to 470-350.")
            assert len(provider.requests) == requests_before + 2
            assert len(session.pending_reviews()) == 1
            version_before_reject = session.tournament.state_version
            audit_before_reject = session.service.audit_history()
            requests_before_reject = len(provider.requests)
            await _send_message(pilot, app, shell, "reject")
            assert len(provider.requests) == requests_before_reject
            assert session.tournament.state_version == version_before_reject
            assert session.service.audit_history() == audit_before_reject
            assert session.pending_reviews() == ()
            rejected_turn = session.conversation_turns[-1]
            assert rejected_turn.assistant_text is not None
            assert "Rejected proposal" in rejected_turn.assistant_text
            assert app.focused is input_widget
            del audit_before

    asyncio.run(scenario())


def test_app_chat_approval_requires_number_when_multiple_pending(tmp_path: Path) -> None:
    path = tmp_path / "conversation.db"
    create_conversation_fixture(path)
    _record_initial_outcomes(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    turns = [
        _tool_turn(
            _call(
                "correct-1",
                "propose_correct_game_result",
                {
                    "division_id": str(division.id),
                    "round_number": 1,
                    "board_number": 1,
                    "score_1": 460,
                    "score_2": 390,
                },
            )
        ),
        _final("Approval needed for board 1. Reply approve or reject."),
        _tool_turn(
            _call(
                "correct-2",
                "propose_correct_game_result",
                {
                    "division_id": str(division.id),
                    "round_number": 1,
                    "board_number": 2,
                    "score_1": 420,
                    "score_2": 380,
                },
            )
        ),
        _final("Approval needed for board 2. Reply approve or reject."),
    ]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        session = TournamentSession(
            assistant=AssistantSessionGateway(provider=provider),
        )
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            await _send_message(pilot, app, shell, "Correct board 1 to 460-390.")
            await _send_message(pilot, app, shell, "Correct board 2 to 420-380.")
            assert len(session.pending_reviews()) == 2
            requests_before = len(provider.requests)
            version_before = session.tournament.state_version
            await _send_message(pilot, app, shell, "approve")
            assert len(provider.requests) == requests_before
            assert session.tournament.state_version == version_before
            assert len(session.pending_reviews()) == 2
            clarification = session.conversation_turns[-1]
            assert clarification.assistant_text is not None
            assert "Multiple approvals are pending" in clarification.assistant_text
            assert "approve N" in clarification.assistant_text

            await _send_message(pilot, app, shell, "approve 2")
            assert len(provider.requests) == requests_before
            assert session.tournament.state_version == version_before + 1
            board_two = session.score_board(2)
            assert board_two is not None
            assert (board_two.score_1, board_two.score_2) == (420, 380)
            assert len(session.pending_reviews()) == 1

    asyncio.run(scenario())


def test_default_gateway_reads_iteration_bound_environment_overrides(tmp_path: Path) -> None:
    path = tmp_path / "bounds.db"
    create_conversation_fixture(path)
    base = {
        "DORNKIRK_LLM_BASE_URL": "https://api.example.test/v1",
        "DORNKIRK_LLM_MODEL": "model-x",
        "DORNKIRK_LLM_API_KEY": "sk-super-secret-123456",
    }
    gateway = build_default_assistant_gateway(
        {
            **base,
            "DORNKIRK_LLM_MAX_ITERATIONS": "20",
            "DORNKIRK_LLM_MAX_TOOL_CALLS_PER_ITERATION": "40",
            "DORNKIRK_LLM_MAX_TOOL_CALLS": "80",
        }
    )
    session = TournamentSession(assistant=gateway)
    try:
        session.open_tournament(path)
        bound_session = _gateway_session(gateway)
        assert bound_session is not None
        assert bound_session.session_bounds == SessionBounds(
            max_iterations=20,
            max_tool_calls_per_iteration=40,
            max_tool_calls=80,
        )
    finally:
        session.close()

    invalid = build_default_assistant_gateway({**base, "DORNKIRK_LLM_MAX_ITERATIONS": "0"})
    assert invalid.available is False
    assert "DORNKIRK_LLM_MAX_ITERATIONS" in invalid.status_text
    assert "sk-super-secret-123456" not in invalid.status_text


def _correction_turns(division: Division, *, round_number: int = 1) -> list[AssistantTurn]:
    return [
        _tool_turn(
            _record_call(
                "correct-board-1",
                division.id,
                board=1,
                score_1=460,
                score_2=390,
                round_number=round_number,
            )
        ),
        _final("Approval needed for board 1."),
        _tool_turn(
            _record_call(
                "correct-board-2",
                division.id,
                board=2,
                score_1=420,
                score_2=400,
                round_number=round_number,
            )
        ),
        _final("Approval needed for board 2."),
    ]


def test_app_chat_approve_all_and_reject_all_without_provider_call(tmp_path: Path) -> None:
    path = tmp_path / "bulk-chat.db"
    create_conversation_fixture(path)
    _record_initial_outcomes(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    turns = [*_correction_turns(division), *_correction_turns(division)]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        session = TournamentSession(assistant=AssistantSessionGateway(provider=provider))
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            input_widget = shell.query_one("#assistant-input", Input)
            await _send_message(pilot, app, shell, "Correct board 1.")
            await _send_message(pilot, app, shell, "Correct board 2.")
            assert len(session.pending_reviews()) == 2
            requests_before = len(provider.requests)
            version_before = session.tournament.state_version

            await _send_message(pilot, app, shell, "approve all")
            assert len(provider.requests) == requests_before
            assert session.pending_reviews() == ()
            assert session.tournament.state_version == version_before + 2
            board_one = session.score_board(1)
            board_two = session.score_board(2)
            assert board_one is not None and (board_one.score_1, board_one.score_2) == (460, 390)
            assert board_two is not None and (board_two.score_1, board_two.score_2) == (420, 400)
            bulk_turn = session.conversation_turns[-1]
            assert bulk_turn.user_message == "approve all"
            assert bulk_turn.assistant_text is not None
            assert "Approved 2 pending item(s)" in bulk_turn.assistant_text
            assert app.focused is input_widget
            assert static_text(shell.query_one("#view-title", Static)) == "Pairings"

            # Two new pending corrections, then reject all.
            await _send_message(pilot, app, shell, "Correct board 1 again.")
            await _send_message(pilot, app, shell, "Correct board 2 again.")
            assert len(session.pending_reviews()) == 2
            requests_before_reject = len(provider.requests)
            version_before_reject = session.tournament.state_version
            audit_before_reject = session.service.audit_history()
            await _send_message(pilot, app, shell, "reject all")
            assert len(provider.requests) == requests_before_reject
            assert session.pending_reviews() == ()
            assert session.tournament.state_version == version_before_reject
            assert session.service.audit_history() == audit_before_reject
            rejected_turn = session.conversation_turns[-1]
            assert rejected_turn.assistant_text is not None
            assert "Rejected 2 pending item(s)" in rejected_turn.assistant_text
            assert app.focused is input_widget

    asyncio.run(scenario())


def test_app_pending_review_confirm_all_and_reject_all(tmp_path: Path) -> None:
    path = tmp_path / "bulk-ui.db"
    create_conversation_fixture(path)
    _record_initial_outcomes(path)
    tournament = _read_tournament(path)
    division = _division(tournament)
    turns = [*_correction_turns(division), *_correction_turns(division)]

    async def scenario() -> None:
        provider = _SequenceProvider(turns)
        session = TournamentSession(assistant=AssistantSessionGateway(provider=provider))
        app = DornkirkTuiApp(session=session, startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            await _send_message(pilot, app, shell, "Correct board 1.")
            await _send_message(pilot, app, shell, "Correct board 2.")
            assert len(session.pending_reviews()) == 2
            requests_before = len(provider.requests)
            version_before = session.tournament.state_version
            await _press(pilot, "escape")
            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            await _press(pilot, "a")
            assert "Approved 2 pending item(s)" in _text(app, "#pending-result")
            assert session.pending_reviews() == ()
            assert session.tournament.state_version == version_before + 2
            assert len(provider.requests) == requests_before
            await _press(pilot, "escape")

            await _send_message(pilot, app, shell, "Correct board 1 again.")
            await _send_message(pilot, app, shell, "Correct board 2 again.")
            assert len(session.pending_reviews()) == 2
            requests_before_reject = len(provider.requests)
            version_before_reject = session.tournament.state_version
            audit_before = session.service.audit_history()
            await _press(pilot, "escape")
            await _press(pilot, "v")
            await _press(pilot, "z")
            assert "Rejected 2 pending item(s)" in _text(app, "#pending-result")
            assert session.pending_reviews() == ()
            assert session.tournament.state_version == version_before_reject
            assert session.service.audit_history() == audit_before
            assert len(provider.requests) == requests_before_reject

    asyncio.run(scenario())
