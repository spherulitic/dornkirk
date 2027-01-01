"""Provider-independent assistant gateway adapter for the optional TUI.

This module is the only TUI module that knows about the E7 assistant core. It
binds a fresh memory-only :class:`~dornkirk.assistant.AssistantSession` to the
shared public ``TournamentService``/``ProposalClient`` whenever a tournament is
opened, updates the session's tournament/division/round scope, and converts E7
turn results into framework-independent conversation view data for the panes.

No provider SDK, SQLite access, transcript persistence, or confirmation/
execution capability exists here. The default launcher builds a BYOK
OpenAI-compatible provider only when environment configuration is present and
valid; missing/invalid configuration leaves the gateway explicitly disconnected
with a credential-safe status instead of crashing.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from dornkirk.application import (
    ChangeSource,
    ProposalClient,
    RequestContext,
    TournamentService,
)
from dornkirk.application.protocols import Clock
from dornkirk.application.registration import (
    PlayerDirectory,
    build_default_wespa_directory,
)
from dornkirk.application.reporting import HtmlReportWriter
from dornkirk.assistant import (
    AssistantSession,
    AssistantTurnResult,
    BoundsConfig,
    Provider,
    ProviderError,
    SessionBounds,
    ToolKind,
    load_openai_compatible_config,
)
from dornkirk.assistant.openai_compatible import OpenAICompatibleProvider
from dornkirk.tui.session import (
    ASSISTANT_CONTEXT,
    AssistantScope,
    ConversationClarificationView,
    ConversationGeneratedArtifact,
    ConversationPendingNotification,
    ConversationQueryArtifact,
    ConversationTurn,
    ConversationTurnError,
    HudFocus,
    hud_focus_for_operation,
)

type SessionFactory = Callable[
    [TournamentService, ProposalClient, Provider, RequestContext],
    AssistantSession,
]
type ProviderFactory = Callable[[], Provider]

ARTIFACT_DIR_ENV = "DORNKIRK_ARTIFACT_DIR"


def _json_text(value: object) -> str:
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, default=str)


def _error_turn(
    message: str,
    category: str = "assistant_error",
    name: str = "AssistantError",
) -> ConversationTurn:
    return ConversationTurn(
        user_message="",
        assistant_text=None,
        finish_reason=None,
        iterations=0,
        tool_call_count=0,
        query_artifacts=(),
        clarifications=(),
        pending_proposals=(),
        pending_groups=(),
        errors=(
            ConversationTurnError(
                category=category,
                name=name,
                message=message,
                operation=None,
                tool_name=None,
            ),
        ),
        conflicts=(),
        ok=False,
    )


def _generated_artifacts_from_result(
    result: AssistantTurnResult,
) -> tuple[ConversationGeneratedArtifact, ...]:
    generated: list[ConversationGeneratedArtifact] = []
    for execution in result.tool_executions:
        if not execution.ok or execution.tool_name != "write_html_artifacts":
            continue
        raw_result = execution.full_payload.get("result")
        if not isinstance(raw_result, dict):
            continue
        output_directory = raw_result.get("output_directory")
        index = raw_result.get("index")
        raw_files = raw_result.get("files")
        raw_overwritten = raw_result.get("overwritten")
        if not isinstance(output_directory, str) or not isinstance(index, str):
            continue
        files = (
            tuple(item for item in raw_files if isinstance(item, str))
            if isinstance(raw_files, list)
            else ()
        )
        overwritten = (
            tuple(item for item in raw_overwritten if isinstance(item, str))
            if isinstance(raw_overwritten, list)
            else ()
        )
        generated.append(
            ConversationGeneratedArtifact(
                output_directory=output_directory,
                index=index,
                files=files,
                overwritten=overwritten,
            )
        )
    return tuple(generated)


def _hud_focus_from_result(result: AssistantTurnResult) -> HudFocus | None:
    focus: HudFocus | None = None
    for execution in result.tool_executions:
        if not execution.ok:
            continue
        if execution.tool_name == "focus_hud":
            arguments = execution.arguments or {}
            raw_view = arguments.get("view")
            if not isinstance(raw_view, str) or raw_view not in {
                "roster",
                "pairings",
                "results",
                "standings",
            }:
                continue
            raw_division = arguments.get("division_id")
            raw_round = arguments.get("round_number")
            raw_board = arguments.get("board_number")
            focus = HudFocus(
                view=raw_view,
                division_id=(
                    None
                    if raw_division is None or isinstance(raw_division, (dict, list, bool))
                    else str(raw_division)
                ),
                round_number=(
                    raw_round
                    if isinstance(raw_round, int) and not isinstance(raw_round, bool)
                    else None
                ),
                board_number=(
                    raw_board
                    if isinstance(raw_board, int) and not isinstance(raw_board, bool)
                    else None
                ),
            )
            continue
        if execution.kind is ToolKind.QUERY and execution.operation is not None:
            candidate = hud_focus_for_operation(execution.operation, execution.arguments)
            if candidate is not None:
                focus = candidate
            continue
        if execution.kind is ToolKind.WORKFLOW and execution.tool_name in {
            "add_player_with_wespa",
            "verify_player_with_wespa",
            "create_round",
            "pair_round",
            "record_game_result",
            "record_no_show",
        }:
            candidate = hud_focus_for_operation(execution.tool_name, execution.arguments)
            if candidate is not None:
                focus = candidate
    return focus


class AssistantSessionGateway:
    """Bind the E7 ``AssistantSession`` to the controller's shared service/client."""

    def __init__(
        self,
        *,
        provider: Provider | None = None,
        provider_factory: ProviderFactory | None = None,
        session_factory: SessionFactory | None = None,
        context: RequestContext | None = None,
        model: str | None = None,
        bounds: BoundsConfig | None = None,
        session_bounds: SessionBounds | None = None,
        provider_label: str | None = None,
        unavailable_reason: str | None = None,
        wespa_directory: PlayerDirectory | None = None,
        clock: Clock | None = None,
        artifact_directory: str | Path | None = None,
    ) -> None:
        if provider is not None and provider_factory is not None:
            raise ValueError("provide either provider or provider_factory, not both")
        if context is not None and context.source is not ChangeSource.ASSISTANT:
            raise ValueError("assistant gateway context must use ChangeSource.ASSISTANT")
        self._context = ASSISTANT_CONTEXT if context is None else context
        self._session_factory = session_factory
        self._model = model
        self._bounds = bounds
        self._wespa_directory = wespa_directory
        self._clock = clock
        self._session_bounds = session_bounds
        self._artifact_writer = (
            None
            if artifact_directory is None or not str(artifact_directory).strip()
            else HtmlReportWriter(Path(artifact_directory))
        )
        self._provider_label = provider_label
        self._provider_factory = provider_factory
        self._provider: Provider | None = provider
        self._configuration_error: str | None = unavailable_reason
        self._bind_error: str | None = None
        self._service: TournamentService | None = None
        self._client: ProposalClient | None = None
        self._session: AssistantSession | None = None
        self._turns: list[ConversationTurn] = []
        if self._provider is None and self._provider_factory is not None:
            try:
                self._provider = self._provider_factory()
            except Exception as exc:
                self._configuration_error = _provider_error_text(exc)
        if self._provider is None and self._configuration_error is None:
            self._configuration_error = "Assistant disconnected (no provider configured)."

    @property
    def available(self) -> bool:
        if self._provider is None:
            return False
        return self._configuration_error is None and self._bind_error is None

    @property
    def status_text(self) -> str:
        if self._configuration_error is not None:
            return f"Assistant disconnected: {self._configuration_error}"
        if self._bind_error is not None:
            return f"Assistant unavailable: {self._bind_error}"
        if self._provider is None:
            return "Assistant disconnected (no provider configured)."
        label = self._provider_label or type(self._provider).__name__
        model = f" model {self._model}" if self._model else ""
        bound = " bound to current tournament" if self._session is not None else " ready"
        return (
            f"Assistant{bound} (provider {label}{model}; memory-only history; "
            "confirm proposals in Pending Review)"
        )

    @property
    def conversation_turns(self) -> tuple[ConversationTurn, ...]:
        return tuple(self._turns)

    @property
    def session(self) -> AssistantSession | None:
        """The currently bound E7 session (inspectable for tests/controller use)."""

        return self._session

    def bind(
        self,
        service: TournamentService,
        client: ProposalClient,
        *,
        scope: AssistantScope,
    ) -> None:
        """Create a fresh memory-only E7 session for the opened tournament."""

        self._service = service
        self._client = client
        self._session = None
        self._bind_error = None
        self._turns.clear()
        if self._provider is None:
            return
        try:
            if self._session_factory is None:
                session = AssistantSession(
                    service,
                    client,
                    self._provider,
                    context=self._context,
                    model=self._model,
                    bounds=self._bounds,
                    session_bounds=self._session_bounds,
                    wespa_directory=self._wespa_directory,
                    clock=self._clock,
                    artifact_writer=self._artifact_writer,
                )
            else:
                session = self._session_factory(
                    service,
                    client,
                    self._provider,
                    self._context,
                )
            session.set_context(
                tournament_id=scope.tournament_id,
                division_id=scope.division_id,
                round_number=scope.round_number,
            )
        except Exception as exc:
            self._session = None
            self._bind_error = _provider_error_text(exc)
            return
        self._session = session

    def unbind(self) -> None:
        """Drop the bound session and clear memory-only conversation history."""

        self._session = None
        self._service = None
        self._client = None
        self._bind_error = None
        self._turns.clear()

    def update_scope(self, scope: AssistantScope) -> None:
        """Update the bound session's tournament/division/round scoping."""

        session = self._session
        if session is None:
            return
        try:
            session.set_context(
                tournament_id=scope.tournament_id,
                division_id=scope.division_id,
                round_number=scope.round_number,
            )
        except Exception:
            # Scope identifiers come from the live tournament; an unexpected
            # invalid scope must not crash the structured TUI.
            return

    def reset_conversation(self) -> None:
        """Clear memory-only conversation history for the current session."""

        self._turns.clear()
        if self._session is not None:
            self._session.reset_history()

    def record_local_turn(self, turn: ConversationTurn) -> None:
        """Append a deterministic local chat exchange without calling the provider."""

        self._turns.append(turn)

    def send_message(self, message: str) -> ConversationTurn:
        """Run one bounded E7 turn and return framework-independent view data."""

        session = self._session
        if session is None or not self.available:
            error = _error_turn(
                self.status_text,
                category="assistant_unavailable",
                name="AssistantUnavailable",
            )
            turn = ConversationTurn(
                user_message=message,
                assistant_text=None,
                finish_reason=None,
                iterations=0,
                tool_call_count=0,
                query_artifacts=(),
                clarifications=(),
                pending_proposals=(),
                pending_groups=(),
                errors=error.errors,
                conflicts=(),
                ok=False,
            )
            return turn
        try:
            result = session.send_message(message)
        except Exception as exc:
            turn = ConversationTurn(
                user_message=message,
                assistant_text=None,
                finish_reason=None,
                iterations=0,
                tool_call_count=0,
                query_artifacts=(),
                clarifications=(),
                pending_proposals=(),
                pending_groups=(),
                errors=(
                    ConversationTurnError(
                        category="assistant_error",
                        name=type(exc).__name__,
                        message=_provider_error_text(exc),
                        operation=None,
                        tool_name=None,
                    ),
                ),
                conflicts=(),
                ok=False,
            )
            self._turns.append(turn)
            return turn
        turn = self._convert_result(result)
        self._turns.append(turn)
        return turn

    @staticmethod
    def _convert_result(result: AssistantTurnResult) -> ConversationTurn:
        artifacts = tuple(
            ConversationQueryArtifact(
                tool_call_id=artifact.tool_call_id,
                tool_name=artifact.tool_name,
                operation=artifact.operation,
                result_handle=artifact.result_handle,
                result_json=_json_text(artifact.payload.get("result")),
                full_json=_json_text(artifact.to_json()),
            )
            for artifact in result.query_artifacts
        )
        clarifications = tuple(
            ConversationClarificationView(
                kind=item.kind,
                message=item.message,
                reference_kind=item.reference_kind,
                query=item.query,
                full_json=_json_text(item.to_json()),
            )
            for item in result.clarifications
        )
        proposals = tuple(
            ConversationPendingNotification(
                kind="proposal",
                identifier=item.proposal_id,
                operation=item.operation,
                description=item.preview.description,
                confirmation_policy=item.confirmation_policy,
                group_id=None,
                proposal_ids=(item.proposal_id,),
                item_count=1,
                failures=(),
                detail_json=_json_text(item.to_json()),
            )
            for item in result.pending_proposals
            if item.group_id is None
        )
        groups = tuple(
            ConversationPendingNotification(
                kind="group",
                identifier=group.group_id,
                operation="proposal_group",
                description=(
                    f"Sequential group with {len(group.items)} accepted item(s) and "
                    f"{len(group.failures)} planning failure(s)"
                ),
                confirmation_policy=group.confirmation_policy,
                group_id=group.group_id,
                proposal_ids=tuple(item.proposal_id for item in group.items),
                item_count=len(group.items),
                failures=tuple(
                    f"{failure.index}: {failure.operation} {failure.error_name} "
                    f"[{failure.error_category.value}] — {failure.message}"
                    for failure in group.failures
                ),
                detail_json=_json_text(group.to_json()),
            )
            for group in result.pending_groups
        )
        errors = tuple(
            ConversationTurnError(
                category=error.category,
                name=error.name,
                message=error.message,
                operation=error.operation,
                tool_name=error.tool_name,
            )
            for error in result.errors
        )
        conflicts = tuple(conflict.message for conflict in result.conflicts)
        return ConversationTurn(
            user_message=result.user_message,
            assistant_text=result.final_text,
            finish_reason=None if result.finish_reason is None else result.finish_reason.value,
            iterations=result.iterations,
            tool_call_count=result.tool_call_count,
            query_artifacts=artifacts,
            clarifications=clarifications,
            pending_proposals=proposals,
            pending_groups=groups,
            errors=errors,
            conflicts=conflicts,
            ok=result.ok,
            hud_focus=_hud_focus_from_result(result),
            generated_artifacts=_generated_artifacts_from_result(result),
        )


def _provider_error_text(exc: Exception) -> str:
    if isinstance(exc, ProviderError):
        return str(exc)
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def build_default_assistant_gateway(
    environ: Mapping[str, str] | None = None,
    *,
    provider: Provider | None = None,
    wespa_directory: PlayerDirectory | None = None,
    clock: Clock | None = None,
    artifact_directory: str | Path | None = None,
) -> AssistantSessionGateway:
    """Build the default launcher gateway (BYOK when configured, else disconnected).

    Missing or invalid BYOK environment configuration leaves the gateway
    disconnected with a credential-safe error status; no key is stored or
    included in the status.
    """

    source = os.environ if environ is None else environ
    resolved_artifact_directory = artifact_directory
    if resolved_artifact_directory is None:
        raw_artifact_dir = source.get(ARTIFACT_DIR_ENV)
        if raw_artifact_dir is not None and raw_artifact_dir.strip():
            resolved_artifact_directory = raw_artifact_dir.strip()
    if provider is not None:
        return AssistantSessionGateway(
            provider=provider,
            wespa_directory=wespa_directory,
            clock=clock,
            artifact_directory=resolved_artifact_directory,
        )
    if wespa_directory is None:
        wespa_directory = build_default_wespa_directory()
    try:
        config = load_openai_compatible_config(source)
        hosted_provider = OpenAICompatibleProvider(config)
        session_bounds = SessionBounds.from_env(source)
    except ProviderError as exc:
        unavailable_gateway = AssistantSessionGateway(
            unavailable_reason=str(exc),
            wespa_directory=wespa_directory,
            clock=clock,
            artifact_directory=resolved_artifact_directory,
        )
        return unavailable_gateway
    except Exception as exc:
        return AssistantSessionGateway(
            unavailable_reason=_provider_error_text(exc),
            wespa_directory=wespa_directory,
            clock=clock,
            artifact_directory=resolved_artifact_directory,
        )
    label = hosted_provider.public_metadata().get("provider", "openai_compatible")
    return AssistantSessionGateway(
        provider=hosted_provider,
        model=config.model,
        provider_label=label,
        session_bounds=session_bounds,
        wespa_directory=wespa_directory,
        clock=clock,
        artifact_directory=resolved_artifact_directory,
    )


__all__ = [
    "ARTIFACT_DIR_ENV",
    "AssistantSessionGateway",
    "ProviderFactory",
    "SessionFactory",
    "build_default_assistant_gateway",
]
