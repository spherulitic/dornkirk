"""UI-agnostic controller/session boundary for the Dornkirk TUI.

The Textual widgets in :mod:`dornkirk.tui.app` only talk to
:class:`TournamentSession`. This module owns the SQLite repository lifecycle
through the public :class:`~dornkirk.storage.SqliteTournamentRepository`
adapter and reads/mutates tournament state only through the public
:class:`~dornkirk.application.TournamentService` API. It intentionally imports
no Textual, SQLite, or assistant-SDK modules so the controller can be tested
(and reused by another front end) without the optional TUI extra.

Standings, round statuses, pairings, outcomes, and roster values are taken
directly from the engine/application objects; the controller only formats them
for display and never recomputes tournament values.
"""

from __future__ import annotations

import contextlib
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol, TypeGuard

from dornkirk.application import (
    Actor,
    ApplicationError,
    AuditEntry,
    AuditValue,
    ChangeSource,
    ConfirmationDecision,
    ConfirmationRequiredError,
    CorrectByeForfeitSpreadInput,
    CorrectGameResultInput,
    OperationRequest,
    Proposal,
    ProposalClient,
    ProposalExecutionResult,
    ProposalGroup,
    ProposalGroupExecutionResult,
    ProposalGroupItemExecutionResult,
    ProposalGroupItemExecutionStatus,
    ProposalGroupItemFailure,
    ProposalPreview,
    RecordGameResultInput,
    RecordNoShowInput,
    RequestContext,
    StaleProposalError,
    TournamentNotFoundError,
    TournamentService,
)
from dornkirk.application.protocols import Clock
from dornkirk.application.registration import (
    PlayerDirectory,
    PlayerRegistrationRequest,
    WespaResolution,
    add_registered_players,
    resolve_wespa_player,
    resolve_wespa_players,
)
from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    DomainError,
    GameOutcome,
    Player,
    PlayerDetails,
    PlayerId,
    Round,
    RoundStatus,
    RulesetRef,
    Tournament,
    TournamentId,
    TournamentStatus,
    WespaValidationStatus,
)
from dornkirk.storage import SqliteTournamentRepository, TournamentStorageError

VIEW_NAMES: tuple[str, ...] = ("roster", "pairings", "results", "standings")

TUI_ACTOR = Actor("tui-director", "Tournament Director")
TUI_CONTEXT = RequestContext(TUI_ACTOR, ChangeSource.HUMAN)
ASSISTANT_ACTOR = Actor("assistant", "Dornkirk Assistant")
ASSISTANT_CONTEXT = RequestContext(ASSISTANT_ACTOR, ChangeSource.ASSISTANT)


class SessionError(Exception):
    """A clear user-facing failure raised by the TUI session/controller."""


class AssistantStatus(Protocol):
    """Minimal assistant status boundary used for header/availability."""

    @property
    def available(self) -> bool: ...

    @property
    def status_text(self) -> str: ...


@dataclass(frozen=True, slots=True)
class AssistantScope:
    """Current tournament/division/round scope identifiers sent to the assistant."""

    tournament_id: TournamentId | None = None
    division_id: DivisionId | None = None
    round_number: int | None = None


@dataclass(frozen=True, slots=True)
class HudFocus:
    """Deterministic request to show specific tournament data in the HUD."""

    view: str
    division_id: str | None = None
    round_number: int | None = None
    board_number: int | None = None


def hud_focus_for_operation(operation: str, arguments: object) -> HudFocus | None:
    """Map one engine operation/input to the HUD view showing its changed data."""

    def value(name: str) -> object:
        if isinstance(arguments, Mapping):
            return arguments.get(name)
        return getattr(arguments, name, None)

    raw_division_id = value("division_id")
    division_id = None if raw_division_id is None else str(raw_division_id)
    raw_round = value("round_number")
    round_number = (
        raw_round if isinstance(raw_round, int) and not isinstance(raw_round, bool) else None
    )
    raw_board = value("board_number")
    board_number = (
        raw_board if isinstance(raw_board, int) and not isinstance(raw_board, bool) else None
    )
    roster_operations = {
        "add_player",
        "add_wespa_player",
        "apply_wespa_player_record",
        "update_player",
        "mark_player_new_unrated",
        "withdraw_player",
        "reinstate_player",
        "add_player_with_wespa",
        "verify_player_with_wespa",
        "assign_player_board",
        "clear_player_board",
    }
    pairing_operations = {
        "create_round",
        "set_draft_round",
        "pair_round",
        "add_draft_board",
        "remove_draft_board",
        "set_draft_board_players",
        "set_draft_board_number",
        "set_draft_board_first_player",
        "add_draft_standalone_outcome",
        "remove_draft_standalone_outcome",
        "start_round",
        "repair_round",
        "record_game_result",
        "correct_game_result",
        "record_no_show",
        "record_make_up_game",
        "convert_game_to_bye_forfeit",
        "correct_bye_forfeit_spread",
        "correct_standalone_outcome_spread",
        "get_round",
        "get_division_rounds",
    }
    if operation in roster_operations:
        return HudFocus(view="roster", division_id=division_id)
    if operation in pairing_operations:
        return HudFocus(
            view="pairings",
            division_id=division_id,
            round_number=round_number,
            board_number=board_number,
        )
    if operation == "get_division_standings":
        return HudFocus(view="standings", division_id=division_id)
    return None


@dataclass(frozen=True, slots=True)
class ConversationQueryArtifact:
    """One grounded engine query result retained independently of model prose."""

    tool_call_id: str
    tool_name: str
    operation: str
    result_handle: str
    result_json: str
    full_json: str


@dataclass(frozen=True, slots=True)
class ConversationClarificationView:
    """Structured clarification/candidate/conflict data from one assistant turn."""

    kind: str
    message: str
    reference_kind: str | None
    query: str | None
    full_json: str


@dataclass(frozen=True, slots=True)
class ConversationPendingNotification:
    """Pending proposal/group notification linking conversation to review."""

    kind: str
    identifier: str
    operation: str
    description: str
    confirmation_policy: str
    group_id: str | None = None
    proposal_ids: tuple[str, ...] = ()
    item_count: int = 0
    failures: tuple[str, ...] = ()
    detail_json: str = ""


@dataclass(frozen=True, slots=True)
class ConversationTurnError:
    """One structured assistant/provider/tool error safe to display."""

    category: str
    name: str
    message: str
    operation: str | None = None
    tool_name: str | None = None


@dataclass(frozen=True, slots=True)
class ConversationGeneratedArtifact:
    """One successful HTML report output produced by an assistant turn."""

    output_directory: str
    index: str
    files: tuple[str, ...] = ()
    overwritten: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    """Framework-independent complete result of one conversation turn."""

    user_message: str
    assistant_text: str | None
    finish_reason: str | None
    iterations: int
    tool_call_count: int
    query_artifacts: tuple[ConversationQueryArtifact, ...]
    clarifications: tuple[ConversationClarificationView, ...]
    pending_proposals: tuple[ConversationPendingNotification, ...]
    pending_groups: tuple[ConversationPendingNotification, ...]
    errors: tuple[ConversationTurnError, ...]
    conflicts: tuple[str, ...]
    ok: bool
    hud_focus: HudFocus | None = None
    generated_artifacts: tuple[ConversationGeneratedArtifact, ...] = ()

    @property
    def pending_notifications(self) -> tuple[ConversationPendingNotification, ...]:
        return self.pending_proposals + self.pending_groups

    @property
    def pending_count(self) -> int:
        return len(self.pending_notifications)


class AssistantGateway(AssistantStatus, Protocol):
    """Controller/gateway boundary for conversation, scope, and memory-only history."""

    def bind(
        self,
        service: TournamentService,
        client: ProposalClient,
        *,
        scope: AssistantScope,
    ) -> None: ...

    def unbind(self) -> None: ...

    def update_scope(self, scope: AssistantScope) -> None: ...

    def send_message(self, message: str) -> ConversationTurn: ...

    def reset_conversation(self) -> None: ...

    def record_local_turn(self, turn: ConversationTurn) -> None: ...

    @property
    def conversation_turns(self) -> tuple[ConversationTurn, ...]: ...


def _is_conversation_gateway(value: object) -> TypeGuard[AssistantGateway]:
    methods = (
        "bind",
        "unbind",
        "update_scope",
        "send_message",
        "reset_conversation",
        "record_local_turn",
    )
    return isinstance(getattr(value, "available", None), bool) and all(
        callable(getattr(value, name, None)) for name in methods
    )


class DisconnectedAssistant:
    """Explicitly unavailable assistant gateway with no provider or SDK."""

    @property
    def available(self) -> bool:
        return False

    @property
    def status_text(self) -> str:
        return (
            "Assistant disconnected (no provider configured; structured browsing, score "
            "entry, pending review, and artifact opening work without it)"
        )

    @property
    def conversation_turns(self) -> tuple[ConversationTurn, ...]:
        return ()

    def bind(
        self,
        service: TournamentService,
        client: ProposalClient,
        *,
        scope: AssistantScope,
    ) -> None:
        del service, client, scope

    def unbind(self) -> None:
        return None

    def update_scope(self, scope: AssistantScope) -> None:
        del scope

    def reset_conversation(self) -> None:
        return None

    def record_local_turn(self, turn: ConversationTurn) -> None:
        del turn
        return None

    def send_message(self, message: str) -> ConversationTurn:
        return ConversationTurn(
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
                    category="assistant_unavailable",
                    name="AssistantUnavailable",
                    message=self.status_text,
                ),
            ),
            conflicts=(),
            ok=False,
        )


@dataclass(frozen=True, slots=True)
class ArtifactOpenResult:
    """Outcome of opening the configured artifact path externally."""

    hint: str | None
    resolved_path: str | None
    opened: bool
    message: str


def _default_artifact_opener(path: Path) -> bool:
    """Open a local artifact with the system browser/handler."""

    return bool(webbrowser.open(path.resolve().as_uri()))


@dataclass(frozen=True, slots=True)
class PlayerEntry:
    """One player parsed from the create-tournament form."""

    name: str
    wespa_id: str | None = None
    rating: int | None = None
    country: str | None = None


@dataclass(frozen=True, slots=True)
class PlayerCandidateChoice:
    """One selectable WESPA directory candidate for an ambiguous player."""

    name: str
    wespa_id: str
    country: str | None
    rating: int | None

    @property
    def label(self) -> str:
        country = self.country or "-"
        rating = "-" if self.rating is None else str(self.rating)
        return f"{self.name} | {country} | rating {rating} | WESPA {self.wespa_id}"


@dataclass(frozen=True, slots=True)
class AmbiguousPlayerChoice:
    """A player entry with capped WESPA candidates requiring a decision."""

    index: int
    name: str
    candidates: tuple[PlayerCandidateChoice, ...]


@dataclass(frozen=True, slots=True)
class PlayerRegistrationPlan:
    """Reusable preflight resolution for the create-tournament form."""

    requests: tuple[PlayerRegistrationRequest, ...]
    resolutions: tuple[WespaResolution, ...]

    @property
    def ambiguous_players(self) -> tuple[AmbiguousPlayerChoice, ...]:
        choices: list[AmbiguousPlayerChoice] = []
        for index, (request, resolution) in enumerate(
            zip(self.requests, self.resolutions, strict=True)
        ):
            if resolution.record is not None or not resolution.candidates:
                continue
            choices.append(
                AmbiguousPlayerChoice(
                    index=index,
                    name=request.name,
                    candidates=tuple(
                        PlayerCandidateChoice(
                            name=candidate.name,
                            wespa_id=candidate.player_id,
                            country=candidate.country,
                            rating=candidate.rating,
                        )
                        for candidate in resolution.candidates
                    ),
                )
            )
        return tuple(choices)


def parse_player_lines(text: str) -> tuple[PlayerEntry, ...]:
    """Parse ``Name | rating | country | wespa_id`` lines from the create form.

    Only the name is required; blank fields and blank/comment lines are ignored.
    """

    entries: list[PlayerEntry] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) > 4:
            raise ValueError(
                f"line {line_number}: expected 'Name | rating | country | wespa_id' "
                "with at most four fields."
            )
        name = parts[0]
        if not name:
            raise ValueError(f"line {line_number}: player name must not be empty.")
        rating: int | None = None
        if len(parts) > 1 and parts[1]:
            try:
                rating = int(parts[1])
            except ValueError:
                raise ValueError(
                    f"line {line_number}: rating must be a non-negative integer."
                ) from None
            if rating < 0:
                raise ValueError(f"line {line_number}: rating must be a non-negative integer.")
        country = parts[2] if len(parts) > 2 and parts[2] else None
        wespa_id = parts[3] if len(parts) > 3 and parts[3] else None
        entries.append(PlayerEntry(name=name, wespa_id=wespa_id, rating=rating, country=country))
    return tuple(entries)


@dataclass(frozen=True, slots=True)
class SessionHeader:
    """Current tournament/division/round context for the shell header."""

    path: str
    tournament_name: str
    status: str
    state_version: int
    ruleset: str
    planned_rounds: int
    division_name: str
    division_position: str
    round_label: str
    artifact_hint: str | None
    assistant_status: str
    assistant_available: bool


@dataclass(frozen=True, slots=True)
class DivisionView:
    """One division choice with direct engine counts."""

    index: int
    name: str
    player_count: int
    round_count: int


@dataclass(frozen=True, slots=True)
class RoundChoice:
    """One existing round in the selected division."""

    number: int
    status: str


@dataclass(frozen=True, slots=True)
class RosterRow:
    """Direct roster values rendered for one player."""

    display_number: int
    player_name: str
    details: str
    status: str
    fixed_board_number: int | None = None


@dataclass(frozen=True, slots=True)
class RosterView:
    """Structured division roster plus an empty-state message."""

    division_name: str | None
    rows: tuple[RosterRow, ...]
    message: str


@dataclass(frozen=True, slots=True)
class BoardRow:
    """Direct board pairing/status values for one round."""

    board_number: int
    player_1: str
    player_2: str
    first: str
    outcome: str
    status: str


@dataclass(frozen=True, slots=True)
class StandaloneRow:
    """Direct standalone bye/forfeit row for one round."""

    kind: str
    player: str
    spread: str


@dataclass(frozen=True, slots=True)
class PairingView:
    """Structured pairings, standalone outcomes, and provenance for one round."""

    round_number: int | None
    round_status: str | None
    provenance: str
    boards: tuple[BoardRow, ...]
    standalone: tuple[StandaloneRow, ...]
    message: str


@dataclass(frozen=True, slots=True)
class RoundResultRow:
    """Results/status summary for one division round."""

    round_number: int
    status: str
    progress: str
    results: str


@dataclass(frozen=True, slots=True)
class ResultsView:
    """All division rounds with their engine-derived statuses/results."""

    rows: tuple[RoundResultRow, ...]
    message: str


@dataclass(frozen=True, slots=True)
class StandingRowView:
    """Direct rules-profile standings values for one player."""

    rank: int
    display_number: int
    player_name: str
    player_status: str
    points: str
    wins: int
    draws: int
    losses: int
    byes: int
    forfeits: int
    games_played: int
    spread: int


@dataclass(frozen=True, slots=True)
class StandingsView:
    """Derived standings rows plus ruleset/empty-state context."""

    ruleset: str
    rows: tuple[StandingRowView, ...]
    message: str


@dataclass(frozen=True, slots=True)
class RefreshResult:
    """Outcome of an explicit refresh from the current service snapshot."""

    version: int
    previous_version: int
    changed: bool
    message: str


class PendingReviewKind(StrEnum):
    """Whether a pending review entry is a single proposal or a sequential group."""

    PROPOSAL = "proposal"
    GROUP = "group"


class PendingActionStatus(StrEnum):
    """Structured outcome of confirming or rejecting pending work."""

    EXECUTED = "executed"
    ALREADY_EXECUTED = "already_executed"
    PARTIAL = "partial"
    STALE = "stale"
    FAILED = "failed"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class ScoreBoard:
    """One board's current result state for the score-entry flow."""

    board_number: int
    player_1_id: PlayerId
    player_1_number: int
    player_1_name: str
    player_2_id: PlayerId
    player_2_number: int
    player_2_name: str
    outcome_kind: str
    outcome_text: str
    status: str
    score_1: int | None
    score_2: int | None
    bye_player_id: PlayerId | None
    bye_spread: int | None
    forfeit_spread: int | None
    can_record_game: bool
    can_record_no_show: bool
    can_correct_game: bool
    can_correct_spread: bool

    @property
    def player_1_label(self) -> str:
        return f"{self.player_1_number} {self.player_1_name}"

    @property
    def player_2_label(self) -> str:
        return f"{self.player_2_number} {self.player_2_name}"

    @property
    def is_unresolved(self) -> bool:
        return self.outcome_kind == "unresolved"

    @property
    def is_game(self) -> bool:
        return self.outcome_kind == "game"

    @property
    def is_bye_forfeit(self) -> bool:
        return self.outcome_kind == "bye_forfeit"


@dataclass(frozen=True, slots=True)
class ScoreEntryView:
    """Selected-round score-entry context and board rows."""

    division_name: str | None
    round_number: int | None
    round_status: str | None
    boards: tuple[ScoreBoard, ...]
    progress: str
    message: str


@dataclass(frozen=True, slots=True)
class ScoreMutationResult:
    """Outcome of one direct human score/no-show mutation through ProposalClient."""

    proposal_id: str
    operation: str
    board_number: int
    state_version: int
    previous_version: int
    audit_entry: AuditEntry | None
    message: str

    @property
    def version(self) -> int:
        """Alias for :attr:`state_version`."""
        return self.state_version


@dataclass(frozen=True, slots=True)
class PendingFailureReview:
    """Structured planning/execution failure from an E7.1 proposal group."""

    index: int
    operation: str
    error_type: str
    error_name: str
    category: str
    message: str
    field: str | None = None
    context: tuple[tuple[str, str], ...] = ()
    diagnostics: tuple[str, ...] = ()
    arguments: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class PendingGroupItemReview:
    """One accepted item inside a pending sequential proposal group."""

    index: int
    proposal_id: str
    operation: str
    description: str
    actor_id: str
    actor_name: str
    source: str
    confirmation_policy: str
    base_state_version: int | None
    target_state_version: int
    status: str
    status_message: str
    is_stale: bool
    stale_reason: str | None
    resolved: tuple[str, ...]
    arguments: tuple[tuple[str, str], ...]
    change_details: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class PendingReviewItem:
    """Faithful structured preview of a pending single proposal or group."""

    review_id: str
    kind: PendingReviewKind
    proposal_id: str | None
    group_id: str | None
    operation: str
    operations: tuple[str, ...]
    description: str
    actor_id: str
    actor_name: str
    source: str
    confirmation_policy: str
    base_state_version: int | None
    base_tournament_id: str | None
    target_state_version: int | None
    is_stale: bool
    stale_reason: str | None
    summary: str
    resolved: tuple[str, ...]
    arguments: tuple[tuple[str, str], ...]
    change_details: tuple[tuple[str, str], ...]
    items: tuple[PendingGroupItemReview, ...] = ()
    failures: tuple[PendingFailureReview, ...] = ()


@dataclass(frozen=True, slots=True)
class PendingActionItemResult:
    """One accepted group item's result formatted for review feedback."""

    index: int
    proposal_id: str
    operation: str
    status: str
    ok: bool
    already_executed: bool
    state_version: int | None
    message: str
    error_type: str | None = None
    error_category: str | None = None
    error_field: str | None = None


@dataclass(frozen=True, slots=True)
class PendingActionOutcome:
    """Structured result of confirming or rejecting a pending proposal/group."""

    review_id: str
    kind: PendingReviewKind
    action: str
    status: PendingActionStatus
    ok: bool
    message: str
    proposal_id: str | None = None
    group_id: str | None = None
    state_version: int | None = None
    previous_version: int | None = None
    execution: ProposalExecutionResult | None = None
    group_execution: ProposalGroupExecutionResult | None = None
    items: tuple[PendingActionItemResult, ...] = ()
    failures: tuple[PendingFailureReview, ...] = ()
    error_type: str | None = None
    error_category: str | None = None
    hud_focus: HudFocus | None = None


@dataclass(frozen=True, slots=True)
class PendingBulkOutcome:
    """Structured result of confirming or rejecting every pending review item."""

    action: str
    ok: bool
    message: str
    outcomes: tuple[PendingActionOutcome, ...] = ()
    hud_focus: HudFocus | None = None


class _ApproveProposalHandler:
    """Explicit operator approval returned by the TUI confirmation action."""

    def confirm(self, preview: ProposalPreview) -> ConfirmationDecision:
        del preview
        return ConfirmationDecision.APPROVE


class _ApproveGroupHandler:
    """Explicit operator approval returned by the TUI group confirmation action."""

    def confirm(self, preview: object) -> ConfirmationDecision:
        del preview
        return ConfirmationDecision.APPROVE


def _format_audit_value(value: AuditValue) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, tuple):
        return ", ".join(str(item) for item in value)
    return str(value)


def _format_argument_value(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (PlayerId, DivisionId, TournamentId)):
        return str(value)
    if isinstance(value, (tuple, list)):
        return ", ".join(_format_argument_value(item) for item in value)
    return str(value)


def _raw_argument_values(arguments: object) -> dict[str, object]:
    if arguments is None or not is_dataclass(arguments) or isinstance(arguments, type):
        return {}
    return {field.name: getattr(arguments, field.name) for field in fields(arguments)}


def _argument_pairs(arguments: object) -> tuple[tuple[str, str], ...]:
    if arguments is None:
        return ()
    if is_dataclass(arguments) and not isinstance(arguments, type):
        return tuple(
            (field.name, _format_argument_value(getattr(arguments, field.name)))
            for field in fields(arguments)
        )
    return (("value", _format_argument_value(arguments)),)


def _change_detail_pairs(details: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(details, tuple):
        return ()
    pairs: list[tuple[str, str]] = []
    for entry in details:
        if isinstance(entry, tuple) and len(entry) == 2:
            key, value = entry
            pairs.append((str(key), _format_audit_value(value)))
    return tuple(pairs)


def _find_division(tournament: Tournament | None, division_id: object) -> Division | None:
    if tournament is None or not isinstance(division_id, DivisionId):
        return None
    for division in tournament.divisions:
        if division.id == division_id:
            return division
    return None


def _find_player(tournament: Tournament | None, player_id: object) -> Player | None:
    if tournament is None or not isinstance(player_id, PlayerId):
        return None
    for division in tournament.divisions:
        for player in division.players:
            if player.id == player_id:
                return player
    return None


def _find_round(
    tournament: Tournament | None,
    division_id: object,
    round_number: object,
) -> Round | None:
    division = _find_division(tournament, division_id)
    if division is None or not isinstance(round_number, int) or isinstance(round_number, bool):
        return None
    for round_ in division.rounds:
        if round_.number == round_number:
            return round_
    return None


def _find_board(
    tournament: Tournament | None,
    division_id: object,
    round_number: object,
    board_number: object,
) -> Board | None:
    round_ = _find_round(tournament, division_id, round_number)
    if round_ is None or not isinstance(board_number, int) or isinstance(board_number, bool):
        return None
    for board in round_.boards:
        if board.number == board_number:
            return board
    return None


def _player_id_label(tournament: Tournament | None, player_id: object) -> str:
    player = _find_player(tournament, player_id)
    if player is not None:
        return _player_label(player)
    return _format_argument_value(player_id)


def _resolve_preview_lines(
    operation: str,
    arguments: object,
    tournament: Tournament | None,
) -> tuple[str, ...]:
    values = _raw_argument_values(arguments)
    lines: list[str] = []
    division_id = values.get("division_id")
    division = _find_division(tournament, division_id)
    if division is not None:
        lines.append(f"Division: {division.name}")
    round_number = values.get("round_number")
    if isinstance(round_number, int) and not isinstance(round_number, bool):
        lines.append(f"Round: {round_number}")
    board_number = values.get("board_number")
    board = _find_board(tournament, division_id, round_number, board_number)
    if board is not None:
        player_1, player_2 = board.players
        lines.append(
            f"Board {board.number}: {_player_id_label(tournament, player_1)} vs "
            f"{_player_id_label(tournament, player_2)}"
        )

    used_keys: set[str] = {"division_id", "round_number", "board_number"}
    if operation in {"record_game_result", "correct_game_result", "record_make_up_game"}:
        score_1 = values.get("score_1")
        score_2 = values.get("score_2")
        if isinstance(score_1, int) and isinstance(score_2, int):
            lines.append(f"Score: {score_1} - {score_2}")
        used_keys.update({"score_1", "score_2"})
    elif operation == "record_no_show":
        absent_id = values.get("absent_player_id")
        absent_label = _player_id_label(tournament, absent_id)
        lines.append(f"Absent player: {absent_label}")
        if board is not None and isinstance(absent_id, PlayerId):
            present_id = board.players[1] if board.players[0] == absent_id else board.players[0]
            lines.append(f"Present player: {_player_id_label(tournament, present_id)}")
        bye_spread = values.get("bye_spread")
        forfeit_spread = values.get("forfeit_spread")
        if bye_spread is None and tournament is not None:
            bye_spread = tournament.default_bye_spread
        if forfeit_spread is None and tournament is not None:
            forfeit_spread = tournament.default_forfeit_spread
        if isinstance(bye_spread, int):
            lines.append(f"Bye spread: {_format_spread(bye_spread)}")
        if isinstance(forfeit_spread, int):
            lines.append(f"Forfeit spread: {_format_spread(forfeit_spread)}")
        used_keys.update({"absent_player_id", "bye_spread", "forfeit_spread"})
    elif operation == "correct_bye_forfeit_spread":
        bye_spread = values.get("bye_spread")
        forfeit_spread = values.get("forfeit_spread")
        if isinstance(bye_spread, int):
            lines.append(f"Bye spread: {_format_spread(bye_spread)}")
        elif bye_spread is None:
            lines.append("Bye spread: unchanged")
        if isinstance(forfeit_spread, int):
            lines.append(f"Forfeit spread: {_format_spread(forfeit_spread)}")
        elif forfeit_spread is None:
            lines.append("Forfeit spread: unchanged")
        used_keys.update({"bye_spread", "forfeit_spread"})
    elif operation == "correct_standalone_outcome_spread":
        player_id = values.get("player_id")
        if isinstance(player_id, PlayerId):
            lines.append(f"Player: {_player_id_label(tournament, player_id)}")
        spread = values.get("spread")
        if isinstance(spread, int):
            lines.append(f"Spread: {_format_spread(spread)}")
        used_keys.update({"player_id", "spread"})

    for key, value in values.items():
        if key in used_keys or value is None:
            continue
        if isinstance(value, PlayerId):
            key_label = key.replace("_", " ").capitalize()
            lines.append(f"{key_label}: {_player_id_label(tournament, value)}")
        elif isinstance(value, DivisionId):
            resolved = _find_division(tournament, value)
            label = resolved.name if resolved is not None else str(value)
            lines.append(f"{key.replace('_', ' ').capitalize()}: {label}")
        elif isinstance(value, (str, int, bool)):
            lines.append(f"{key.replace('_', ' ').capitalize()}: {_format_argument_value(value)}")
    return tuple(lines)


def _failure_review(failure: ProposalGroupItemFailure) -> PendingFailureReview:
    context = tuple(
        (str(key), _format_argument_value(value)) for key, value in failure.context.items()
    )
    diagnostics = tuple(
        f"{diagnostic.code.value}: {diagnostic.message}" for diagnostic in failure.diagnostics
    )
    return PendingFailureReview(
        index=failure.index,
        operation=failure.operation,
        error_type=failure.error_type,
        error_name=failure.error_name,
        category=failure.error_category.value,
        message=failure.message,
        field=failure.field,
        context=context,
        diagnostics=diagnostics,
        arguments=_argument_pairs(failure.arguments),
    )


def _stale_reason(
    *,
    base_state_version: int | None,
    base_tournament_id: TournamentId | None,
    base_tournament: Tournament | None,
    current: Tournament | None,
) -> str | None:
    if base_state_version is None:
        if current is None:
            return None
        return (
            "Prepared against the empty repository, but a tournament now exists at "
            f"v{current.state_version}."
        )
    if current is None:
        return f"Prepared against v{base_state_version}, but the repository is now empty."
    if current.state_version != base_state_version or (
        base_tournament_id is not None and current.id != base_tournament_id
    ):
        return (
            f"Prepared against v{base_state_version}, but the current state is "
            f"v{current.state_version}."
        )
    if base_tournament is not None and current != base_tournament:
        return (
            f"Prepared against a different v{base_state_version} snapshot than the current state."
        )
    return None


def _optional_path(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return Path(text).expanduser()


def _remove_database_files(path: Path) -> None:
    for candidate in (
        path,
        Path(f"{path}-journal"),
        Path(f"{path}-wal"),
        Path(f"{path}-shm"),
    ):
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


def _format_details(player: Player) -> str:
    details = player.details
    parts: list[str] = []
    if details.rating is not None:
        parts.append(f"Rating {details.rating}")
    if details.country is not None:
        parts.append(details.country)
    if details.wespa_id is not None:
        parts.append(f"WESPA {details.wespa_id}")
    return " · ".join(parts) if parts else "-"


def _player_label(player: Player) -> str:
    return f"{player.display_number} {player.details.name}"


def _format_spread(value: int) -> str:
    return f"{value:+d}"


def _format_provenance(round_: Round) -> str:
    provenance = round_.pairing_provenance
    if provenance is None:
        return "none (manual draft or unstarted round)"
    seed_label = str(provenance.seed) if provenance.seed is not None else "(none)"
    return (
        f"strategy {provenance.strategy_identifier} v{provenance.strategy_version}, "
        f"seed {seed_label}, "
        f"ruleset {provenance.ruleset.identifier} {provenance.ruleset.version}"
    )


def _board_outcome_text(
    board: Board,
    labels: Mapping[PlayerId, str],
    round_status: RoundStatus,
) -> tuple[str, str]:
    outcome = board.outcome
    if outcome is None:
        status = "draft" if round_status is RoundStatus.DRAFT else "unresolved"
        return "-", status
    player_1, player_2 = board.players
    label_1 = labels.get(player_1, str(player_1))
    label_2 = labels.get(player_2, str(player_2))
    if isinstance(outcome, GameOutcome):
        return f"{label_1} {outcome.score_1} - {outcome.score_2} {label_2}", "recorded"
    if isinstance(outcome, ByeForfeitOutcome):
        bye_id = outcome.bye_player_id
        forfeit_id = player_2 if bye_id == player_1 else player_1
        bye_label = labels.get(bye_id, str(bye_id))
        forfeit_label = labels.get(forfeit_id, str(forfeit_id))
        return (
            f"Bye: {bye_label} ({_format_spread(outcome.bye_spread)}); "
            f"Forfeit: {forfeit_label} ({_format_spread(outcome.forfeit_spread)})",
            "recorded",
        )


def _round_result_parts(round_: Round, labels: Mapping[PlayerId, str]) -> list[str]:
    parts: list[str] = []
    for board in round_.boards:
        outcome = board.outcome
        if outcome is None:
            continue
        player_1, player_2 = board.players
        label_1 = labels.get(player_1, str(player_1))
        label_2 = labels.get(player_2, str(player_2))
        if isinstance(outcome, GameOutcome):
            parts.append(
                f"Board {board.number}: {label_1} {outcome.score_1} - {outcome.score_2} {label_2}"
            )
        elif isinstance(outcome, ByeForfeitOutcome):
            bye_id = outcome.bye_player_id
            forfeit_id = player_2 if bye_id == player_1 else player_1
            bye_label = labels.get(bye_id, str(bye_id))
            forfeit_label = labels.get(forfeit_id, str(forfeit_id))
            parts.append(
                f"Board {board.number}: bye {bye_label} "
                f"({_format_spread(outcome.bye_spread)}), forfeit {forfeit_label} "
                f"({_format_spread(outcome.forfeit_spread)})"
            )
    for standalone in round_.standalone_outcomes:
        label = labels.get(standalone.player_id, str(standalone.player_id))
        parts.append(f"{label} {standalone.kind.value} ({_format_spread(standalone.spread)})")
    return parts


class TournamentSession:
    """Own one opened/created tournament repository and expose structured views."""

    def __init__(
        self,
        *,
        assistant: AssistantStatus | None = None,
        proposal_client_factory: Callable[[TournamentService], ProposalClient] | None = None,
        artifact_opener: Callable[[Path], bool] | None = None,
        wespa_directory: PlayerDirectory | None = None,
        clock: Clock | None = None,
    ) -> None:
        status: AssistantStatus = DisconnectedAssistant() if assistant is None else assistant
        self._assistant: AssistantStatus = status
        self._assistant_gateway: AssistantGateway | None = (
            status if _is_conversation_gateway(status) else None
        )
        self._proposal_client_factory = proposal_client_factory
        self._artifact_opener: Callable[[Path], bool] = (
            _default_artifact_opener if artifact_opener is None else artifact_opener
        )
        self._repository: SqliteTournamentRepository | None = None
        self._service: TournamentService | None = None
        self._proposal_client: ProposalClient | None = None
        self._tournament: Tournament | None = None
        self._path: Path | None = None
        self._artifact_hint: Path | None = None
        self._wespa_directory = wespa_directory
        self._clock = clock
        self._division_index = 0
        self._round_number: int | None = None
        self._last_refresh_version: int | None = None
        self._dismissed_proposal_ids: set[str] = set()
        self._dismissed_group_ids: set[str] = set()
        self.status_note = "Ready."

    @property
    def assistant(self) -> AssistantStatus:
        """The injected assistant status/gateway (disconnected by default)."""

        return self._assistant

    @property
    def conversation_turns(self) -> tuple[ConversationTurn, ...]:
        """Memory-only conversation turns for the currently open tournament."""

        gateway = self._assistant_gateway
        if gateway is None:
            return ()
        return gateway.conversation_turns

    @property
    def conversation_available(self) -> bool:
        return (
            self.is_open
            and self._assistant_gateway is not None
            and self._assistant_gateway.available
        )

    @property
    def service(self) -> TournamentService:
        """Shared public application service for the open tournament."""

        return self._require_service()

    @property
    def proposal_client(self) -> ProposalClient:
        """Shared session ProposalClient used for human and assistant pending work."""

        if self._proposal_client is None:
            raise SessionError("No tournament is open.")
        return self._proposal_client

    @property
    def client(self) -> ProposalClient:
        """Alias for :attr:`proposal_client`."""

        return self.proposal_client

    @property
    def assistant_status(self) -> str:
        return self._assistant.status_text

    @property
    def assistant_available(self) -> bool:
        return self._assistant.available

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def artifact_hint(self) -> Path | None:
        return self._artifact_hint

    @property
    def is_open(self) -> bool:
        return self._service is not None and self._tournament is not None

    @property
    def tournament(self) -> Tournament:
        return self._require_tournament()

    @property
    def division_count(self) -> int:
        return len(self._require_tournament().divisions)

    @property
    def selected_division_index(self) -> int | None:
        if self._current_division() is None:
            return None
        return self._division_index

    @property
    def selected_division_name(self) -> str | None:
        division = self._current_division()
        return None if division is None else division.name

    @property
    def selected_round_number(self) -> int | None:
        return self._round_number

    @property
    def round_numbers(self) -> tuple[int, ...]:
        division = self._current_division()
        if division is None:
            return ()
        return tuple(round_.number for round_ in division.rounds)

    def _require_service(self) -> TournamentService:
        if self._service is None:
            raise SessionError("No tournament is open.")
        return self._service

    def _require_client(self) -> ProposalClient:
        if self._proposal_client is None:
            raise SessionError("No tournament is open.")
        return self._proposal_client

    def _require_tournament(self) -> Tournament:
        if self._tournament is None:
            raise SessionError("No tournament is open.")
        return self._tournament

    def _assistant_scope(self) -> AssistantScope:
        tournament = self._tournament
        division = self._current_division()
        return AssistantScope(
            tournament_id=None if tournament is None else tournament.id,
            division_id=None if division is None else division.id,
            round_number=self._round_number,
        )

    def _bind_assistant(self) -> None:
        gateway = self._assistant_gateway
        if gateway is None or self._service is None or self._proposal_client is None:
            return
        gateway.bind(self._service, self._proposal_client, scope=self._assistant_scope())

    def _unbind_assistant(self) -> None:
        gateway = self._assistant_gateway
        if gateway is not None:
            gateway.unbind()

    def _notify_assistant_scope(self) -> None:
        gateway = self._assistant_gateway
        if gateway is not None and self._service is not None:
            gateway.update_scope(self._assistant_scope())

    def _assistant_pending_reviews(self) -> tuple[PendingReviewItem, ...]:
        return tuple(review for review in self.pending_reviews() if review.source == "assistant")

    @staticmethod
    def _format_pending_review_choices(reviews: tuple[PendingReviewItem, ...]) -> str:
        lines = [
            "Multiple approvals are pending. Reply 'approve N' or 'reject N', "
            "or 'approve all' / 'reject all':"
        ]
        for index, review in enumerate(reviews, start=1):
            identifier = review.proposal_id or review.group_id or review.review_id
            lines.append(f"{index}. {review.kind.value} {identifier}: {review.operation}")
        return "\n".join(lines)

    def _local_approval_turn(
        self,
        message: str,
        assistant_text: str,
        *,
        ok: bool,
        hud_focus: HudFocus | None = None,
    ) -> ConversationTurn:
        return ConversationTurn(
            user_message=message,
            assistant_text=assistant_text,
            finish_reason=None,
            iterations=0,
            tool_call_count=0,
            query_artifacts=(),
            clarifications=(),
            pending_proposals=(),
            pending_groups=(),
            errors=(),
            conflicts=(),
            ok=ok,
            hud_focus=hud_focus,
        )

    def _handle_chat_approval(self, message: str) -> ConversationTurn | None:
        reviews = self._assistant_pending_reviews()
        if not reviews:
            return None
        tokens = message.strip().split()
        if not tokens:
            return None
        action_word = tokens[0].casefold()
        approve_words = {"approve", "approved", "confirm", "confirmed", "yes", "y"}
        reject_words = {"reject", "rejected", "deny", "denied", "no", "n"}
        if action_word in approve_words:
            action = "approve"
        elif action_word in reject_words:
            action = "reject"
        else:
            return None
        target_tokens = tokens[1:]
        if len(target_tokens) == 1 and target_tokens[0].casefold() == "all":
            bulk = self._bulk_pending_reviews(reviews, action=action)
            assistant_text = bulk.message
            remaining = self._assistant_pending_reviews()
            if remaining:
                assistant_text += "\n" + self._format_pending_review_choices(remaining)
            return self._local_approval_turn(
                message,
                assistant_text,
                ok=bulk.ok,
                hud_focus=bulk.hud_focus,
            )
        review: PendingReviewItem | None = None
        if not target_tokens:
            if len(reviews) == 1:
                review = reviews[0]
            else:
                return self._local_approval_turn(
                    message,
                    self._format_pending_review_choices(reviews),
                    ok=True,
                )
        elif len(target_tokens) == 1:
            target = target_tokens[0]
            if target.isdigit():
                index = int(target) - 1
                if 0 <= index < len(reviews):
                    review = reviews[index]
            else:
                for candidate in reviews:
                    identifiers = {
                        candidate.review_id,
                        candidate.proposal_id,
                        candidate.group_id,
                    }
                    if target in identifiers:
                        review = candidate
                        break
            if review is None:
                return self._local_approval_turn(
                    message,
                    "Unknown approval target. " + self._format_pending_review_choices(reviews),
                    ok=False,
                )
        else:
            return self._local_approval_turn(
                message,
                self._format_pending_review_choices(reviews),
                ok=True,
            )
        try:
            if review.kind is PendingReviewKind.PROPOSAL:
                if review.proposal_id is None:
                    raise SessionError("Selected pending proposal has no proposal id.")
                outcome = (
                    self.confirm_pending_proposal(review.proposal_id)
                    if action == "approve"
                    else self.reject_pending_proposal(review.proposal_id)
                )
            elif review.kind is PendingReviewKind.GROUP:
                if review.group_id is None:
                    raise SessionError("Selected pending group has no group id.")
                outcome = (
                    self.confirm_pending_group(review.group_id)
                    if action == "approve"
                    else self.reject_pending_group(review.group_id)
                )
            else:
                raise SessionError("Selected pending review cannot be approved in chat.")
        except SessionError as exc:
            return self._local_approval_turn(
                message,
                f"Approval failed: {exc}",
                ok=False,
            )
        assistant_text = outcome.message
        remaining = self._assistant_pending_reviews()
        if remaining:
            if len(remaining) == 1:
                next_review = remaining[0]
                assistant_text += (
                    " One approval remains; reply 'approve' or 'reject' in chat (or press v)."
                )
                del next_review
            else:
                assistant_text += (
                    " Remaining approvals: "
                    + "; ".join(
                        f"{index}. {item.kind.value} "
                        f"{item.proposal_id or item.group_id or item.review_id}: "
                        f"{item.operation}"
                        for index, item in enumerate(remaining, start=1)
                    )
                    + ". Reply 'approve N' or 'reject N'."
                )
        return self._local_approval_turn(
            message,
            assistant_text,
            ok=outcome.ok,
            hud_focus=outcome.hud_focus,
        )

    def send_conversation_message(self, text: str) -> ConversationTurn:
        """Run one assistant conversation turn against the shared service/client.

        Conversation history remains memory-only in the bound gateway. Provider
        failures are returned as structured conversation errors; an explicitly
        disconnected assistant raises a clear ``SessionError``.
        """

        if not self.is_open:
            raise SessionError("No tournament is open.")
        message = text.strip()
        if not message:
            raise SessionError("Conversation message must not be empty.")
        gateway = self._assistant_gateway
        if gateway is None or not gateway.available:
            raise SessionError(f"Assistant unavailable: {self.assistant_status}")
        approval_turn = self._handle_chat_approval(message)
        if approval_turn is not None:
            gateway.record_local_turn(approval_turn)
            if approval_turn.assistant_text:
                self.status_note = approval_turn.assistant_text
            return approval_turn
        self._notify_assistant_scope()
        version_before = None if self._tournament is None else self._tournament.state_version
        try:
            turn = gateway.send_message(message)
        except SessionError:
            raise
        except Exception as exc:
            raise SessionError(f"Assistant request failed: {exc}") from exc
        if turn.generated_artifacts:
            latest = turn.generated_artifacts[-1]
            self._artifact_hint = Path(latest.index)
            self.status_note = (
                f"Assistant wrote {len(latest.files)} HTML artifact(s) to "
                f"{latest.output_directory}; press b to open {latest.index}."
            )
            if turn.errors:
                self.status_note += (
                    f" Assistant error: {turn.errors[0].name} — {turn.errors[0].message}"
                )
        elif turn.pending_count:
            bulk_hint = " or 'approve all' / 'reject all'" if turn.pending_count > 1 else ""
            self.status_note = (
                f"Assistant turn complete: {len(turn.query_artifacts)} query artifact(s), "
                f"{turn.pending_count} pending item(s) — reply 'approve' or 'reject' "
                f"{bulk_hint} in chat (or open Pending Review with v) without another "
                "model call."
            )
        elif turn.errors:
            self.status_note = f"Assistant error: {turn.errors[0].name} — {turn.errors[0].message}"
        else:
            self.status_note = (
                f"Assistant turn complete: {turn.tool_call_count} tool call(s), "
                f"{len(turn.query_artifacts)} query artifact(s)."
            )
        if self._service is not None and self._tournament is not None:
            current = self._service.get_tournament()
            if current.state_version != version_before:
                note = self.status_note
                unverified = [
                    f"{player.details.name} ({division.name})"
                    for division in current.divisions
                    for player in division.players
                    if player.details.wespa_validation.status
                    not in (
                        WespaValidationStatus.VERIFIED,
                        WespaValidationStatus.CONFIRMED_NEW,
                    )
                ]
                if unverified:
                    note += (
                        " Unverified players must be resolved before start: "
                        + ", ".join(unverified)
                        + "."
                    )
                self._apply_snapshot(current, note)
        return turn

    def reset_conversation(self) -> None:
        """Clear memory-only assistant conversation history."""

        gateway = self._assistant_gateway
        if gateway is not None:
            gateway.reset_conversation()
        self.status_note = "Conversation history cleared (memory-only)."

    def set_artifact_hint(self, path: str | Path | None) -> None:
        """Set or clear the session's external artifact path hint."""

        self._artifact_hint = _optional_path(path)
        if self._artifact_hint is None:
            self.status_note = "Artifact hint cleared."
        else:
            self.status_note = f"Artifact hint set to {self._artifact_hint}."

    def _resolve_artifact_target(
        self,
        override: str | Path | None = None,
    ) -> tuple[str | None, Path | None, str]:
        hint = self._artifact_hint if override is None else _optional_path(override)
        if hint is None:
            return (
                None,
                None,
                "No artifact path configured. Launch with --artifacts PATH or set the "
                "artifact hint to open a generated report.",
            )
        hint_text = str(hint)
        if not hint.exists():
            return (
                hint_text,
                None,
                f"Artifact path not found: {hint}. Generate artifacts first or pass "
                "--artifacts PATH.",
            )
        if hint.is_dir():
            for filename in ("report.html", "batch_report.html", "index.html"):
                candidate = hint / filename
                if candidate.is_file():
                    return hint_text, candidate, ""
            return (
                hint_text,
                None,
                f"Artifact directory {hint} does not contain report.html, "
                "batch_report.html, or index.html.",
            )
        if not hint.is_file():
            return hint_text, None, f"Artifact path is not a file or directory: {hint}."
        return hint_text, hint, ""

    def open_artifact(self, path: str | Path | None = None) -> ArtifactOpenResult:
        """Open the configured artifact externally through the injectable opener."""

        hint_text, target, error = self._resolve_artifact_target(path)
        if target is None:
            message = error
            self.status_note = message
            return ArtifactOpenResult(hint_text, None, False, message)
        try:
            opened = bool(self._artifact_opener(target))
        except Exception as exc:
            message = (
                f"Could not open artifact {target}: {type(exc).__name__}: {exc} "
                "(headless environment or no browser handler?)"
            )
            self.status_note = message
            return ArtifactOpenResult(hint_text, str(target), False, message)
        if not opened:
            message = (
                f"Could not open artifact {target}: the system browser/handler reported "
                "failure (headless environment or no browser available?)."
            )
            self.status_note = message
            return ArtifactOpenResult(hint_text, str(target), False, message)
        message = f"Opened artifact externally: {target}"
        self.status_note = message
        return ArtifactOpenResult(hint_text, str(target), True, message)

    def _current_division(self) -> Division | None:
        if self._tournament is None or not self._tournament.divisions:
            return None
        index = min(max(self._division_index, 0), len(self._tournament.divisions) - 1)
        return self._tournament.divisions[index]

    def _current_round(self) -> Round | None:
        division = self._current_division()
        if division is None or self._round_number is None:
            return None
        for round_ in division.rounds:
            if round_.number == self._round_number:
                return round_
        return None

    def _replace_loaded(
        self,
        repository: SqliteTournamentRepository,
        service: TournamentService,
        tournament: Tournament,
        path: Path,
        artifact_hint: Path | None,
    ) -> None:
        previous_repository = self._repository
        proposal_client = (
            ProposalClient(service)
            if self._proposal_client_factory is None
            else self._proposal_client_factory(service)
        )
        self._repository = repository
        self._service = service
        self._proposal_client = proposal_client
        self._tournament = tournament
        self._path = path
        self._artifact_hint = artifact_hint
        self._division_index = 0
        self._round_number = None
        self._dismissed_proposal_ids = set()
        self._dismissed_group_ids = set()
        division = self._current_division()
        if division is not None and division.rounds:
            self._round_number = division.rounds[-1].number
        self._last_refresh_version = tournament.state_version
        if previous_repository is not None and previous_repository is not repository:
            previous_repository.close()
        self._bind_assistant()

    def open_tournament(
        self,
        path: str | Path,
        *,
        artifact_hint: str | Path | None = None,
    ) -> None:
        """Open an existing tournament database through the public repository adapter."""

        raw_path = str(path).strip()
        if not raw_path:
            raise SessionError("Enter a tournament file path.")
        file_path = Path(raw_path).expanduser()
        repository: SqliteTournamentRepository | None = None
        try:
            repository = SqliteTournamentRepository.open(file_path)
            service = TournamentService(repository)
            tournament = service.get_tournament()
        except Exception as exc:
            if repository is not None:
                repository.close()
            if isinstance(exc, TournamentNotFoundError):
                raise SessionError(f"Tournament file contains no tournament: {file_path}") from exc
            if isinstance(exc, (TournamentStorageError, OSError)):
                raise SessionError(str(exc)) from exc
            raise SessionError(f"Could not open tournament file {file_path}: {exc}") from exc
        self._replace_loaded(
            repository,
            service,
            tournament,
            file_path,
            _optional_path(artifact_hint),
        )
        self.status_note = (
            f"Opened {tournament.name!r} from {file_path} (v{tournament.state_version})."
        )

    @staticmethod
    def _validate_new_tournament(
        *,
        path: str | Path,
        name: str,
        ruleset_identifier: str,
        ruleset_version: str,
        planned_rounds: int,
        default_bye_spread: int,
        default_forfeit_spread: int,
        division_name: str,
        players: Sequence[PlayerEntry],
    ) -> tuple[Path, str, RulesetRef, str, tuple[PlayerRegistrationRequest, ...]]:
        raw_path = str(path).strip()
        if not raw_path:
            raise SessionError("Enter a path for the new tournament file.")
        file_path = Path(raw_path).expanduser()
        if file_path.exists() or file_path.is_symlink():
            raise SessionError(f"Refusing to overwrite existing tournament file: {file_path}")
        if not file_path.parent.is_dir():
            raise SessionError(f"Parent directory does not exist for tournament file: {file_path}")

        cleaned_name = name.strip()
        if not cleaned_name:
            raise SessionError("Tournament name must not be empty.")
        cleaned_division = division_name.strip()
        if not cleaned_division:
            raise SessionError("Division name must not be empty.")
        if isinstance(planned_rounds, bool) or planned_rounds <= 0:
            raise SessionError("Planned rounds must be a positive integer.")
        for field_name, value in (
            ("Default bye spread", default_bye_spread),
            ("Default forfeit spread", default_forfeit_spread),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise SessionError(f"{field_name} must be an integer.")
        try:
            ruleset = RulesetRef(ruleset_identifier, ruleset_version)
        except Exception as exc:
            raise SessionError(f"Invalid ruleset: {exc}") from exc
        try:
            requests = tuple(
                PlayerRegistrationRequest(
                    name=entry.name,
                    wespa_id=entry.wespa_id,
                    rating=entry.rating,
                    country=entry.country,
                )
                for entry in players
            )
            # Validate the manual fields before any network or file I/O.
            for request in requests:
                PlayerDetails(
                    name=request.name,
                    wespa_id=request.wespa_id,
                    rating=request.rating,
                    country=request.country,
                )
        except Exception as exc:
            raise SessionError(f"Invalid player entry: {exc}") from exc
        return file_path, cleaned_name, ruleset, cleaned_division, requests

    def prepare_creation(
        self,
        path: str | Path,
        *,
        name: str,
        ruleset_identifier: str = "wespa",
        ruleset_version: str = "0.1",
        planned_rounds: int = 5,
        default_bye_spread: int = 100,
        default_forfeit_spread: int = -100,
        division_name: str = "Open",
        players: Sequence[PlayerEntry] = (),
    ) -> PlayerRegistrationPlan:
        """Validate the create form and resolve roster entries before any DB write."""

        (
            _file_path,
            _cleaned_name,
            _ruleset,
            _cleaned_division,
            requests,
        ) = self._validate_new_tournament(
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
        resolutions = resolve_wespa_players(
            self._wespa_directory,
            requests,
            clock=self._clock,
        )
        return PlayerRegistrationPlan(requests=requests, resolutions=resolutions)

    def _apply_candidate_selections(
        self,
        requests: Sequence[PlayerRegistrationRequest],
        resolutions: Sequence[WespaResolution],
        selections: Mapping[int, str],
    ) -> tuple[WespaResolution, ...]:
        finalized: list[WespaResolution] = []
        for index, (request, resolution) in enumerate(zip(requests, resolutions, strict=True)):
            chosen = selections.get(index)
            if chosen is None:
                finalized.append(resolution)
                continue
            allowed = {candidate.player_id for candidate in resolution.candidates}
            if chosen not in allowed:
                raise SessionError(
                    f"Selected WESPA candidate {chosen!r} is not a valid choice for "
                    f"{request.name!r}."
                )
            selected_resolution = resolve_wespa_player(
                self._wespa_directory,
                PlayerRegistrationRequest(
                    name=request.name,
                    wespa_id=chosen,
                    rating=request.rating,
                    country=request.country,
                    display_number=request.display_number,
                ),
                clock=self._clock,
            )
            finalized.append(selected_resolution)
        return tuple(finalized)

    def create_tournament(
        self,
        path: str | Path,
        *,
        name: str,
        ruleset_identifier: str = "wespa",
        ruleset_version: str = "0.1",
        planned_rounds: int = 5,
        default_bye_spread: int = 100,
        default_forfeit_spread: int = -100,
        division_name: str = "Open",
        players: Sequence[PlayerEntry] = (),
        artifact_hint: str | Path | None = None,
        preflight: PlayerRegistrationPlan | None = None,
        selected_wespa_ids: Mapping[int, str] | None = None,
    ) -> None:
        """Create a new tournament database through public application APIs."""

        (
            file_path,
            cleaned_name,
            ruleset,
            cleaned_division,
            requests,
        ) = self._validate_new_tournament(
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
        if preflight is not None:
            if preflight.requests != requests:
                raise SessionError(
                    "Player roster changed during setup; submit the create form again."
                )
            resolutions = self._apply_candidate_selections(
                requests,
                preflight.resolutions,
                {} if selected_wespa_ids is None else selected_wespa_ids,
            )
        else:
            if selected_wespa_ids:
                raise SessionError("Candidate selections require a registration preflight.")
            resolutions = resolve_wespa_players(
                self._wespa_directory,
                requests,
                clock=self._clock,
            )

        repository: SqliteTournamentRepository | None = None
        created = False
        try:
            repository = SqliteTournamentRepository.create_file(file_path)
            created = True
            service = TournamentService(repository)
            service.create_tournament(
                name=cleaned_name,
                ruleset=ruleset,
                planned_rounds=planned_rounds,
                default_bye_spread=default_bye_spread,
                default_forfeit_spread=default_forfeit_spread,
                context=TUI_CONTEXT,
            )
            tournament = service.add_division(cleaned_division, context=TUI_CONTEXT)
            division_id = self._division_id_named(tournament, cleaned_division)
            registration = add_registered_players(
                service,
                division_id,
                requests,
                resolutions,
                context=TUI_CONTEXT,
            )
            tournament = registration.tournament
        except Exception as exc:
            if repository is not None:
                repository.close()
            if created:
                _remove_database_files(file_path)
            if isinstance(exc, SessionError):
                raise
            raise SessionError(f"Could not create tournament file {file_path}: {exc}") from exc

        self._replace_loaded(
            repository,
            service,
            tournament,
            file_path,
            _optional_path(artifact_hint),
        )
        verified = registration.verified_count
        unverified_names = registration.unverified_names
        if unverified_names:
            self.status_note = (
                f"Created {tournament.name!r} in {file_path} "
                f"(v{tournament.state_version}); {verified} WESPA-verified, "
                f"{len(unverified_names)} unverified (verify or confirm new before starting): "
                + ", ".join(unverified_names)
                + "."
            )
        elif registration.players:
            self.status_note = (
                f"Created {tournament.name!r} in {file_path} "
                f"(v{tournament.state_version}); all {verified} players WESPA-verified."
            )
        else:
            self.status_note = (
                f"Created {tournament.name!r} in {file_path} (v{tournament.state_version})."
            )

    @staticmethod
    def _division_id_named(tournament: Tournament, name: str) -> DivisionId:
        for division in tournament.divisions:
            if division.name == name:
                return division.id
        raise SessionError(f"Created division {name!r} was not found in the tournament.")

    def refresh(self) -> RefreshResult:
        """Re-read the current service snapshot without mutating tournament state."""

        service = self._require_service()
        previous_snapshot = self._require_tournament()
        previous_version = previous_snapshot.state_version
        try:
            tournament = service.get_tournament()
        except Exception as exc:
            raise SessionError(f"Could not refresh tournament: {exc}") from exc
        self._tournament = tournament
        self._clamp_selection()
        self._last_refresh_version = tournament.state_version
        self._notify_assistant_scope()
        changed = tournament != previous_snapshot
        suffix = "state updated" if changed else "no changes"
        message = f"Refreshed to v{tournament.state_version} ({suffix})."
        self.status_note = message
        return RefreshResult(
            version=tournament.state_version,
            previous_version=previous_version,
            changed=changed,
            message=message,
        )

    def close(self) -> None:
        """Close the repository cleanly; safe to call more than once."""

        repository = self._repository
        self._repository = None
        self._service = None
        self._proposal_client = None
        self._tournament = None
        self._path = None
        self._artifact_hint = None
        self._division_index = 0
        self._round_number = None
        self._last_refresh_version = None
        self._dismissed_proposal_ids = set()
        self._dismissed_group_ids = set()
        self._unbind_assistant()
        if repository is not None:
            repository.close()

    def _clamp_selection(self) -> None:
        tournament = self._tournament
        if tournament is None or not tournament.divisions:
            self._division_index = 0
            self._round_number = None
            return
        self._division_index = min(max(self._division_index, 0), len(tournament.divisions) - 1)
        division = tournament.divisions[self._division_index]
        numbers = [round_.number for round_ in division.rounds]
        if not numbers:
            self._round_number = None
        elif self._round_number not in numbers:
            self._round_number = numbers[-1]

    def select_division_index(self, index: int) -> bool:
        """Select a division by display index, preserving the round when available."""

        tournament = self._require_tournament()
        if not tournament.divisions:
            return False
        clamped = min(max(index, 0), len(tournament.divisions) - 1)
        if clamped == self._division_index:
            return False
        preferred_round = self._round_number
        self._division_index = clamped
        division = tournament.divisions[clamped]
        numbers = [round_.number for round_ in division.rounds]
        if not numbers:
            self._round_number = None
        elif preferred_round in numbers:
            self._round_number = preferred_round
        else:
            self._round_number = numbers[-1]
        self._notify_assistant_scope()
        return True

    def select_division_id(self, division_id: str | DivisionId) -> bool:
        """Select a division by canonical id, preserving round when available."""

        tournament = self._require_tournament()
        target = str(division_id)
        for index, division in enumerate(tournament.divisions):
            if str(division.id) == target:
                return self.select_division_index(index)
        return False

    def apply_hud_focus(self, focus: HudFocus) -> bool:
        """Apply a HUD focus target to selection state without changing data."""

        if focus.view not in VIEW_NAMES:
            return False
        if focus.division_id is not None:
            self.select_division_id(focus.division_id)
        if focus.round_number is not None:
            self.select_round(focus.round_number)
        return True

    def next_division(self) -> bool:
        """Move to the next division; returns False at the boundary."""

        tournament = self._require_tournament()
        if not tournament.divisions or self._division_index >= len(tournament.divisions) - 1:
            return False
        return self.select_division_index(self._division_index + 1)

    def previous_division(self) -> bool:
        """Move to the previous division; returns False at the boundary."""

        tournament = self._require_tournament()
        if not tournament.divisions or self._division_index <= 0:
            return False
        return self.select_division_index(self._division_index - 1)

    def select_round(self, number: int) -> bool:
        """Select an existing round number in the current division."""

        division = self._current_division()
        if division is None:
            return False
        if number not in {round_.number for round_ in division.rounds}:
            return False
        if number == self._round_number:
            return False
        self._round_number = number
        self._notify_assistant_scope()
        return True

    def next_round(self) -> bool:
        """Move to the next round in the division; returns False at the boundary."""

        numbers = self.round_numbers
        if not numbers:
            return False
        if self._round_number is None:
            self._round_number = numbers[0]
            self._notify_assistant_scope()
            return True
        try:
            position = numbers.index(self._round_number)
        except ValueError:
            self._round_number = numbers[-1]
            self._notify_assistant_scope()
            return True
        if position >= len(numbers) - 1:
            return False
        self._round_number = numbers[position + 1]
        self._notify_assistant_scope()
        return True

    def previous_round(self) -> bool:
        """Move to the previous round in the division; returns False at the boundary."""

        numbers = self.round_numbers
        if not numbers:
            return False
        if self._round_number is None:
            self._round_number = numbers[-1]
            self._notify_assistant_scope()
            return True
        try:
            position = numbers.index(self._round_number)
        except ValueError:
            self._round_number = numbers[-1]
            self._notify_assistant_scope()
            return True
        if position <= 0:
            return False
        self._round_number = numbers[position - 1]
        self._notify_assistant_scope()
        return True

    def division_choices(self) -> tuple[DivisionView, ...]:
        tournament = self._require_tournament()
        return tuple(
            DivisionView(
                index=index,
                name=division.name,
                player_count=len(division.players),
                round_count=len(division.rounds),
            )
            for index, division in enumerate(tournament.divisions)
        )

    def round_choices(self) -> tuple[RoundChoice, ...]:
        division = self._current_division()
        if division is None:
            return ()
        return tuple(
            RoundChoice(number=round_.number, status=round_.status.value)
            for round_ in division.rounds
        )

    def header(self) -> SessionHeader:
        """Build the shell's current context/status header values."""

        tournament = self._require_tournament()
        if self._path is None:
            raise SessionError("No tournament path is open.")
        division = self._current_division()
        if division is None:
            division_name = "No divisions"
            division_position = "-"
            round_label = "No division selected"
        else:
            division_name = division.name
            division_position = f"{self._division_index + 1}/{len(tournament.divisions)}"
            numbers = [round_.number for round_ in division.rounds]
            if not numbers:
                round_label = f"No rounds yet ({len(numbers)}/{tournament.planned_rounds} created)"
            elif self._round_number is None:
                round_label = "No round selected"
            else:
                round_ = self._current_round()
                if round_ is None:
                    round_label = "No round selected"
                else:
                    round_label = f"Round {round_.number}/{len(numbers)} ({round_.status.value})"
        return SessionHeader(
            path=str(self._path),
            tournament_name=tournament.name,
            status=tournament.status.value,
            state_version=tournament.state_version,
            ruleset=f"{tournament.ruleset.identifier} {tournament.ruleset.version}",
            planned_rounds=tournament.planned_rounds,
            division_name=division_name,
            division_position=division_position,
            round_label=round_label,
            artifact_hint=(str(self._artifact_hint) if self._artifact_hint is not None else None),
            assistant_status=self._assistant.status_text,
            assistant_available=self._assistant.available,
        )

    def roster_view(self) -> RosterView:
        """Return roster rows directly from the selected division snapshot."""

        self._require_service()
        division = self._current_division()
        if division is None:
            return RosterView(None, (), "No divisions in this tournament.")
        rows = tuple(
            RosterRow(
                display_number=player.display_number,
                player_name=player.details.name,
                details=_format_details(player),
                status=player.status.value,
                fixed_board_number=player.fixed_board_number,
            )
            for player in division.players
        )
        message = "" if rows else f"No players in division {division.name!r}."
        return RosterView(division.name, rows, message)

    def pairings_view(self) -> PairingView:
        """Return selected-round pairings/outcomes/provenance from the engine snapshot."""

        self._require_service()
        tournament = self._require_tournament()
        division = self._current_division()
        if division is None:
            return PairingView(None, None, "", (), (), "No divisions in this tournament.")
        if not division.rounds:
            return PairingView(
                None,
                None,
                "",
                (),
                (),
                f"No rounds yet in division {division.name!r} "
                f"(planned {tournament.planned_rounds}).",
            )
        round_ = self._current_round()
        if round_ is None:
            return PairingView(None, None, "", (), (), "No round selected.")
        labels = {player.id: _player_label(player) for player in division.players}
        boards: list[BoardRow] = []
        for board in round_.boards:
            outcome_text, status = _board_outcome_text(board, labels, round_.status)
            first = "-"
            if board.first_player_id is not None:
                first = labels.get(board.first_player_id, str(board.first_player_id))
            boards.append(
                BoardRow(
                    board_number=board.number,
                    player_1=labels.get(board.players[0], str(board.players[0])),
                    player_2=labels.get(board.players[1], str(board.players[1])),
                    first=first,
                    outcome=outcome_text,
                    status=status,
                )
            )
        standalone = tuple(
            StandaloneRow(
                kind=outcome.kind.value,
                player=labels.get(outcome.player_id, str(outcome.player_id)),
                spread=_format_spread(outcome.spread),
            )
            for outcome in round_.standalone_outcomes
        )
        message = ""
        if not boards and not standalone:
            if round_.status is RoundStatus.DRAFT:
                message = f"Draft round {round_.number} has no boards or standalone outcomes yet."
            else:
                message = f"Round {round_.number} has no boards or standalone outcomes."
        return PairingView(
            round_number=round_.number,
            round_status=round_.status.value,
            provenance=_format_provenance(round_),
            boards=tuple(boards),
            standalone=standalone,
            message=message,
        )

    def results_view(self) -> ResultsView:
        """Return status/result summaries for every round in the selected division."""

        self._require_service()
        division = self._current_division()
        if division is None:
            return ResultsView((), "No divisions in this tournament.")
        if not division.rounds:
            return ResultsView((), f"No rounds yet in division {division.name!r}.")
        labels = {player.id: _player_label(player) for player in division.players}
        rows: list[RoundResultRow] = []
        for round_ in division.rounds:
            if round_.participants is None:
                progress = "-"
            else:
                progress = f"{len(round_.resolved_player_ids)}/{len(round_.participants)} resolved"
            parts = _round_result_parts(round_, labels)
            results = "; ".join(parts) if parts else "No outcomes recorded"
            rows.append(
                RoundResultRow(
                    round_number=round_.number,
                    status=round_.status.value,
                    progress=progress,
                    results=results,
                )
            )
        return ResultsView(tuple(rows), "")

    def standings_view(self) -> StandingsView:
        """Return derived standings directly from the application/rules query."""

        service = self._require_service()
        tournament = self._require_tournament()
        division = self._current_division()
        ruleset_label = f"{tournament.ruleset.identifier} {tournament.ruleset.version}"
        if division is None:
            return StandingsView(ruleset_label, (), "No divisions in this tournament.")
        try:
            standings = service.get_division_standings(division.id)
        except Exception as exc:
            return StandingsView(
                ruleset_label,
                (),
                f"Standings unavailable: {exc}",
            )
        rows = tuple(
            StandingRowView(
                rank=row.rank,
                display_number=row.display_number,
                player_name=row.player_name,
                player_status=row.player_status.value,
                points=str(row.points),
                wins=row.wins,
                draws=row.draws,
                losses=row.losses,
                byes=row.byes,
                forfeits=row.forfeits,
                games_played=row.games_played,
                spread=row.spread,
            )
            for row in standings.rows
        )
        message = "" if rows else f"No players in division {division.name!r}."
        return StandingsView(
            f"{standings.ruleset.identifier} {standings.ruleset.version}",
            rows,
            message,
        )

    def _apply_snapshot(self, tournament: Tournament, message: str) -> None:
        self._tournament = tournament
        self._clamp_selection()
        self._last_refresh_version = tournament.state_version
        self._notify_assistant_scope()
        self.status_note = message

    def _sync_snapshot(self, message: str) -> Tournament | None:
        service = self._service
        if service is None:
            return None
        try:
            tournament = service.get_tournament()
        except Exception:
            return None
        self._apply_snapshot(tournament, message)
        return tournament

    def _selected_round_for_mutation(self, round_number: int | None) -> tuple[Division, Round]:
        self._require_service()
        division = self._current_division()
        if division is None:
            raise SessionError("No division selected.")
        target = self._round_number if round_number is None else round_number
        if target is None:
            raise SessionError("No round selected.")
        for round_ in division.rounds:
            if round_.number == target:
                return division, round_
        raise SessionError(f"Division {division.name!r} has no round {target}.")

    def score_entry_view(self) -> ScoreEntryView:
        """Return score-entry context and boards for the selected round."""

        self._require_service()
        tournament = self._require_tournament()
        division = self._current_division()
        if division is None:
            return ScoreEntryView(
                None,
                None,
                None,
                (),
                "-",
                "No divisions in this tournament.",
            )
        if not division.rounds:
            return ScoreEntryView(
                division.name,
                None,
                None,
                (),
                "-",
                f"No rounds yet in division {division.name!r} "
                f"(planned {tournament.planned_rounds}).",
            )
        round_ = self._current_round()
        if round_ is None:
            return ScoreEntryView(
                division.name,
                None,
                None,
                (),
                "-",
                "No round selected.",
            )
        players = {player.id: player for player in division.players}
        labels = {player.id: _player_label(player) for player in division.players}
        tournament_in_progress = tournament.status is TournamentStatus.IN_PROGRESS
        boards: list[ScoreBoard] = []
        for board in round_.boards:
            player_1_id, player_2_id = board.players
            player_1 = players.get(player_1_id)
            player_2 = players.get(player_2_id)
            outcome_text, status_text = _board_outcome_text(board, labels, round_.status)
            outcome = board.outcome
            outcome_kind = "unresolved"
            score_1: int | None = None
            score_2: int | None = None
            bye_player_id: PlayerId | None = None
            bye_spread: int | None = None
            forfeit_spread: int | None = None
            if isinstance(outcome, GameOutcome):
                outcome_kind = "game"
                score_1 = outcome.score_1
                score_2 = outcome.score_2
            elif isinstance(outcome, ByeForfeitOutcome):
                outcome_kind = "bye_forfeit"
                bye_player_id = outcome.bye_player_id
                bye_spread = outcome.bye_spread
                forfeit_spread = outcome.forfeit_spread
            in_progress_board = tournament_in_progress and round_.status is RoundStatus.IN_PROGRESS
            can_record = in_progress_board and outcome is None
            can_correct = (
                tournament_in_progress
                and round_.status is not RoundStatus.DRAFT
                and isinstance(outcome, GameOutcome)
            )
            can_correct_spread = (
                tournament_in_progress
                and round_.status is not RoundStatus.DRAFT
                and isinstance(outcome, ByeForfeitOutcome)
            )
            boards.append(
                ScoreBoard(
                    board_number=board.number,
                    player_1_id=player_1_id,
                    player_1_number=(player_1.display_number if player_1 is not None else 0),
                    player_1_name=(
                        player_1.details.name if player_1 is not None else str(player_1_id)
                    ),
                    player_2_id=player_2_id,
                    player_2_number=(player_2.display_number if player_2 is not None else 0),
                    player_2_name=(
                        player_2.details.name if player_2 is not None else str(player_2_id)
                    ),
                    outcome_kind=outcome_kind,
                    outcome_text=outcome_text,
                    status=status_text,
                    score_1=score_1,
                    score_2=score_2,
                    bye_player_id=bye_player_id,
                    bye_spread=bye_spread,
                    forfeit_spread=forfeit_spread,
                    can_record_game=can_record,
                    can_record_no_show=can_record,
                    can_correct_game=can_correct,
                    can_correct_spread=can_correct_spread,
                )
            )
        if round_.participants is None:
            progress = "-"
        else:
            progress = f"{len(round_.resolved_player_ids)}/{len(round_.participants)} resolved"
        message = ""
        if not boards:
            if round_.status is RoundStatus.DRAFT:
                message = f"Draft round {round_.number} has no boards to score yet."
            else:
                message = f"Round {round_.number} has no boards to score."
        elif round_.status is RoundStatus.DRAFT:
            message = f"Round {round_.number} is draft; start the round before entering results."
        return ScoreEntryView(
            division.name,
            round_.number,
            round_.status.value,
            tuple(boards),
            progress,
            message,
        )

    def score_board(self, board_number: int) -> ScoreBoard | None:
        """Return one board's score-entry data from the selected round."""

        for board in self.score_entry_view().boards:
            if board.board_number == board_number:
                return board
        return None

    def next_unresolved_board(self, after_board: int | None = None) -> int | None:
        """Return the next unresolved board number, wrapping after the current board."""

        view = self.score_entry_view()
        if view.round_status != RoundStatus.IN_PROGRESS.value:
            return None
        unresolved = sorted(board.board_number for board in view.boards if board.is_unresolved)
        if not unresolved:
            return None
        if after_board is None:
            return unresolved[0]
        for number in unresolved:
            if number > after_board:
                return number
        return unresolved[0]

    def _execute_human_mutation(
        self,
        operation: str,
        arguments: object,
        *,
        board_number: int,
        message_factory: Callable[[int], str],
    ) -> ScoreMutationResult:
        client = self._require_client()
        tournament = self._require_tournament()
        previous_version = tournament.state_version
        try:
            proposal = client.create_proposal(operation, arguments, context=TUI_CONTEXT)
            execution = client.execute(proposal.proposal_id)
        except ConfirmationRequiredError as exc:
            raise SessionError(f"{exc} Open pending reviews (v) to confirm or reject it.") from exc
        except (ApplicationError, DomainError, ValueError) as exc:
            raise SessionError(f"{operation} failed: {exc}") from exc
        message = f"{message_factory(execution.state_version)} (proposal {proposal.proposal_id})"
        self._apply_snapshot(execution.tournament, message)
        return ScoreMutationResult(
            proposal_id=proposal.proposal_id,
            operation=operation,
            board_number=board_number,
            state_version=execution.state_version,
            previous_version=previous_version,
            audit_entry=execution.audit_entry,
            message=message,
        )

    def record_score(
        self,
        board_number: int,
        score_1: int,
        score_2: int,
        *,
        round_number: int | None = None,
    ) -> ScoreMutationResult:
        """Record a routine game result through ProposalClient with human attribution."""

        division, round_ = self._selected_round_for_mutation(round_number)
        return self._execute_human_mutation(
            "record_game_result",
            RecordGameResultInput(
                division_id=division.id,
                round_number=round_.number,
                board_number=board_number,
                score_1=score_1,
                score_2=score_2,
            ),
            board_number=board_number,
            message_factory=lambda version: (
                f"Recorded board {board_number}: {score_1}-{score_2} (v{version})."
            ),
        )

    record_game_result = record_score

    def correct_score(
        self,
        board_number: int,
        score_1: int,
        score_2: int,
        *,
        round_number: int | None = None,
    ) -> ScoreMutationResult:
        """Correct an existing game result through ProposalClient with human attribution."""

        division, round_ = self._selected_round_for_mutation(round_number)
        return self._execute_human_mutation(
            "correct_game_result",
            CorrectGameResultInput(
                division_id=division.id,
                round_number=round_.number,
                board_number=board_number,
                score_1=score_1,
                score_2=score_2,
            ),
            board_number=board_number,
            message_factory=lambda version: (
                f"Corrected board {board_number} to {score_1}-{score_2} (v{version})."
            ),
        )

    correct_game_result = correct_score

    def record_no_show(
        self,
        board_number: int,
        absent_player_id: PlayerId,
        *,
        bye_spread: int | None = None,
        forfeit_spread: int | None = None,
        round_number: int | None = None,
    ) -> ScoreMutationResult:
        """Record a no-show bye/forfeit pair through ProposalClient."""

        division, round_ = self._selected_round_for_mutation(round_number)
        absent_label = _player_id_label(self._tournament, absent_player_id)
        return self._execute_human_mutation(
            "record_no_show",
            RecordNoShowInput(
                division_id=division.id,
                round_number=round_.number,
                board_number=board_number,
                absent_player_id=absent_player_id,
                bye_spread=bye_spread,
                forfeit_spread=forfeit_spread,
            ),
            board_number=board_number,
            message_factory=lambda version: (
                f"Recorded no-show on board {board_number} ({absent_label} absent) (v{version})."
            ),
        )

    def correct_no_show_spread(
        self,
        board_number: int,
        *,
        bye_spread: int | None = None,
        forfeit_spread: int | None = None,
        round_number: int | None = None,
    ) -> ScoreMutationResult:
        """Correct one or both bye/forfeit spreads on a board through ProposalClient."""

        division, round_ = self._selected_round_for_mutation(round_number)
        return self._execute_human_mutation(
            "correct_bye_forfeit_spread",
            CorrectByeForfeitSpreadInput(
                division_id=division.id,
                round_number=round_.number,
                board_number=board_number,
                bye_spread=bye_spread,
                forfeit_spread=forfeit_spread,
            ),
            board_number=board_number,
            message_factory=lambda version: (
                f"Corrected board {board_number} bye/forfeit spreads (v{version})."
            ),
        )

    def _pending_proposal_review(
        self,
        proposal: Proposal,
        current: Tournament | None,
    ) -> PendingReviewItem:
        preview = proposal.preview
        tournament = proposal.base_tournament if proposal.base_tournament is not None else current
        stale_reason = _stale_reason(
            base_state_version=preview.base_state_version,
            base_tournament_id=preview.base_tournament_id,
            base_tournament=proposal.base_tournament,
            current=current,
        )
        resolved = _resolve_preview_lines(preview.operation, preview.arguments, tournament)
        summary = " · ".join(resolved) if resolved else preview.description
        return PendingReviewItem(
            review_id=f"{PendingReviewKind.PROPOSAL.value}:{proposal.proposal_id}",
            kind=PendingReviewKind.PROPOSAL,
            proposal_id=proposal.proposal_id,
            group_id=None,
            operation=preview.operation,
            operations=(preview.operation,),
            description=preview.description,
            actor_id=preview.actor.identifier,
            actor_name=preview.actor.display_name,
            source=preview.source.value,
            confirmation_policy=preview.confirmation_policy.value,
            base_state_version=preview.base_state_version,
            base_tournament_id=(
                None if preview.base_tournament_id is None else str(preview.base_tournament_id)
            ),
            target_state_version=preview.target_state_version,
            is_stale=stale_reason is not None,
            stale_reason=stale_reason,
            summary=summary,
            resolved=resolved,
            arguments=_argument_pairs(preview.arguments),
            change_details=_change_detail_pairs(preview.change_details),
        )

    def _pending_group_review(
        self,
        group: ProposalGroup,
        current: Tournament | None,
    ) -> PendingReviewItem:
        client = self._require_client()
        recorded = {
            execution.index: execution
            for execution in client.get_group_item_executions(group.group_id)
        }
        if recorded:
            last_recorded = max(recorded.values(), key=lambda execution: execution.index)
            if current is not None and current == last_recorded.tournament:
                group_stale_reason: str | None = None
            elif current is None:
                group_stale_reason = (
                    f"Prepared group execution history from "
                    f"v{last_recorded.state_version}, but the repository is now empty."
                )
            else:
                group_stale_reason = (
                    f"State changed after group item {last_recorded.index} executed "
                    f"(recorded v{last_recorded.state_version}, current "
                    f"v{current.state_version})."
                )
        else:
            group_stale_reason = _stale_reason(
                base_state_version=group.base_state_version,
                base_tournament_id=group.base_tournament_id,
                base_tournament=group.base_tournament,
                current=current,
            )
        item_reviews: list[PendingGroupItemReview] = []
        for item in group.items:
            item_tournament = item.base_tournament if item.base_tournament is not None else current
            resolved = _resolve_preview_lines(item.operation, item.arguments, item_tournament)
            execution = recorded.get(item.index)
            if execution is not None:
                status = "executed"
                status_message = (
                    f"Executed at v{execution.state_version} (proposal {execution.proposal_id})."
                )
                item_stale = False
                stale_reason = None
            elif group_stale_reason is not None:
                status = "stale"
                stale_reason = (
                    _stale_reason(
                        base_state_version=item.base_state_version,
                        base_tournament_id=item.base_tournament_id,
                        base_tournament=item.base_tournament,
                        current=current,
                    )
                    or group_stale_reason
                )
                status_message = stale_reason
                item_stale = True
            else:
                status = "pending"
                status_message = "Pending confirmation."
                item_stale = False
                stale_reason = None
            item_reviews.append(
                PendingGroupItemReview(
                    index=item.index,
                    proposal_id=item.proposal_id,
                    operation=item.operation,
                    description=item.description,
                    actor_id=item.context.actor.identifier,
                    actor_name=item.context.actor.display_name,
                    source=item.context.source.value,
                    confirmation_policy=item.confirmation_policy.value,
                    base_state_version=item.base_state_version,
                    target_state_version=item.target_state_version,
                    status=status,
                    status_message=status_message,
                    is_stale=item_stale,
                    stale_reason=stale_reason,
                    resolved=resolved,
                    arguments=_argument_pairs(item.arguments),
                    change_details=_change_detail_pairs(item.change_details),
                )
            )
        items = tuple(item_reviews)
        group_resolved: list[str] = []
        group_arguments: list[tuple[str, str]] = []
        group_change_details: list[tuple[str, str]] = []
        for item_review in items:
            prefix = f"Item {item_review.index} ({item_review.proposal_id})"
            group_resolved.extend(f"{prefix}: {line}" for line in item_review.resolved)
            group_arguments.extend(
                (f"item[{item_review.index}].{key}", value) for key, value in item_review.arguments
            )
            group_change_details.extend(
                (f"item[{item_review.index}].{key}", value)
                for key, value in item_review.change_details
            )
        failures = tuple(_failure_review(failure) for failure in group.failures)
        preview = group.preview
        summary = (
            f"{len(items)} accepted item(s), {len(failures)} planning failure(s), "
            f"policy {preview.confirmation_policy.value}"
        )
        return PendingReviewItem(
            review_id=f"{PendingReviewKind.GROUP.value}:{group.group_id}",
            kind=PendingReviewKind.GROUP,
            proposal_id=None,
            group_id=group.group_id,
            operation="proposal_group",
            operations=tuple(item.operation for item in group.items),
            description=(
                f"Sequential group with {len(items)} accepted item(s) and "
                f"{len(failures)} planning failure(s)"
            ),
            actor_id=preview.actor.identifier,
            actor_name=preview.actor.display_name,
            source=preview.source.value,
            confirmation_policy=preview.confirmation_policy.value,
            base_state_version=preview.base_state_version,
            base_tournament_id=(
                None if preview.base_tournament_id is None else str(preview.base_tournament_id)
            ),
            target_state_version=preview.target_state_version,
            is_stale=group_stale_reason is not None,
            stale_reason=group_stale_reason,
            summary=summary,
            resolved=tuple(group_resolved),
            arguments=tuple(group_arguments),
            change_details=tuple(group_change_details),
            items=items,
            failures=failures,
        )

    def pending_reviews(self) -> tuple[PendingReviewItem, ...]:
        """List pending single proposals and sequential groups for review.

        Executed/rejected items are excluded; stale entries remain inspectable with a
        clear stale reason and cannot mutate state on confirmation.
        """

        service = self._require_service()
        client = self._require_client()
        try:
            current = service.get_tournament()
        except TournamentNotFoundError:
            current = None
        reviews: list[PendingReviewItem] = []
        for proposal in client.list_proposals():
            if proposal.proposal_id in self._dismissed_proposal_ids:
                continue
            if client.get_proposal_execution(proposal.proposal_id) is not None:
                continue
            reviews.append(self._pending_proposal_review(proposal, current))
        for group in client.list_groups():
            if group.group_id in self._dismissed_group_ids:
                continue
            if client.is_group_executed(group.group_id):
                continue
            reviews.append(self._pending_group_review(group, current))
        return tuple(reviews)

    @staticmethod
    def _action_item_result(
        item: ProposalGroupItemExecutionResult,
    ) -> PendingActionItemResult:
        if item.ok:
            if item.already_executed:
                message = f"Already executed at v{item.state_version}."
            else:
                message = f"Executed at v{item.state_version}."
        elif item.failure is not None:
            message = (
                f"{item.failure.error_name} [{item.failure.error_category.value}]: "
                f"{item.failure.message}"
            )
        else:
            message = item.status.value
        failure = item.failure
        return PendingActionItemResult(
            index=item.index,
            proposal_id=item.proposal_id,
            operation=item.operation,
            status=item.status.value,
            ok=item.ok,
            already_executed=item.already_executed,
            state_version=item.state_version,
            message=message,
            error_type=None if failure is None else failure.error_type,
            error_category=(None if failure is None else failure.error_category.value),
            error_field=None if failure is None else failure.field,
        )

    def _stale_proposal_outcome(
        self,
        proposal_id: str,
        error: StaleProposalError,
        previous_version: int | None,
    ) -> PendingActionOutcome:
        message = f"Proposal {proposal_id} is stale; no changes applied. {error}"
        self._sync_snapshot(message)
        return PendingActionOutcome(
            review_id=f"{PendingReviewKind.PROPOSAL.value}:{proposal_id}",
            kind=PendingReviewKind.PROPOSAL,
            action="confirm",
            status=PendingActionStatus.STALE,
            ok=False,
            message=message,
            proposal_id=proposal_id,
            state_version=self._tournament.state_version if self._tournament is not None else None,
            previous_version=previous_version,
            error_type=f"{type(error).__module__}.{type(error).__qualname__}",
            error_category="state_conflict",
        )

    def _confirm_single_review(self, review: PendingReviewItem) -> PendingActionOutcome:
        if review.kind is PendingReviewKind.PROPOSAL:
            if review.proposal_id is None:
                raise SessionError("Pending proposal has no proposal id.")
            return self.confirm_pending_proposal(review.proposal_id)
        if review.kind is PendingReviewKind.GROUP:
            if review.group_id is None:
                raise SessionError("Pending group has no group id.")
            return self.confirm_pending_group(review.group_id)
        raise SessionError("Pending review cannot be confirmed in bulk.")

    def _bulk_confirm_reviews(
        self,
        reviews: tuple[PendingReviewItem, ...],
        *,
        action: str,
    ) -> PendingBulkOutcome:
        """Approve multiple pending items as one sequential package when possible."""
        client = self._require_client()
        outcomes: list[PendingActionOutcome] = []
        active: list[PendingReviewItem] = []
        current_version = self._require_tournament().state_version
        for review in reviews:
            if review.is_stale:
                identifier = review.proposal_id or review.group_id or review.review_id
                outcomes.append(
                    PendingActionOutcome(
                        review_id=review.review_id,
                        kind=review.kind,
                        action="confirm",
                        status=PendingActionStatus.STALE,
                        ok=False,
                        message=f"Pending item {identifier} is stale; no changes applied.",
                        proposal_id=review.proposal_id,
                        group_id=review.group_id,
                        state_version=current_version,
                        previous_version=current_version,
                    )
                )
            else:
                active.append(review)
        if not active:
            return self._finish_bulk_outcome(action, reviews, outcomes)
        if len(active) == 1:
            try:
                outcomes.append(self._confirm_single_review(active[0]))
            except SessionError as exc:
                outcomes.append(self._failed_bulk_outcome(active[0], str(exc)))
            return self._finish_bulk_outcome(action, reviews, outcomes)

        requests: list[OperationRequest] = []
        contexts: list[RequestContext] = []
        for review in active:
            try:
                if review.kind is PendingReviewKind.PROPOSAL:
                    if review.proposal_id is None:
                        raise SessionError("Pending proposal has no proposal id.")
                    proposal = client.get_proposal(review.proposal_id)
                    contexts.append(proposal.context)
                    requests.append(OperationRequest(proposal.operation, proposal.arguments))
                elif review.kind is PendingReviewKind.GROUP:
                    if review.group_id is None:
                        raise SessionError("Pending group has no group id.")
                    group = client.get_group(review.group_id)
                    contexts.append(group.context)
                    requests.extend(
                        OperationRequest(item.operation, item.arguments) for item in group.items
                    )
                else:
                    raise SessionError("Pending review cannot be confirmed in bulk.")
            except (ApplicationError, SessionError) as exc:
                outcomes.append(self._failed_bulk_outcome(review, str(exc)))

        if requests and contexts and all(context == contexts[0] for context in contexts):
            try:
                combined = client.create_group(requests, context=contexts[0])
                outcome = self.confirm_pending_group(combined.group_id)
            except (ApplicationError, DomainError, SessionError, ValueError) as exc:
                for review in active:
                    outcomes.append(self._failed_bulk_outcome(review, str(exc)))
            else:
                for review in active:
                    if review.proposal_id is not None:
                        self._dismissed_proposal_ids.add(review.proposal_id)
                    if review.group_id is not None:
                        self._dismissed_group_ids.add(review.group_id)
                outcomes.append(outcome)
        else:
            for review in active:
                try:
                    outcomes.append(self._confirm_single_review(review))
                except SessionError as exc:
                    outcomes.append(self._failed_bulk_outcome(review, str(exc)))
        return self._finish_bulk_outcome(action, reviews, outcomes)

    def _failed_bulk_outcome(
        self,
        review: PendingReviewItem,
        message: str,
    ) -> PendingActionOutcome:
        current_version = None if self._tournament is None else self._tournament.state_version
        return PendingActionOutcome(
            review_id=review.review_id,
            kind=review.kind,
            action="confirm",
            status=PendingActionStatus.FAILED,
            ok=False,
            message=message,
            proposal_id=review.proposal_id,
            group_id=review.group_id,
            state_version=current_version,
        )

    def _finish_bulk_outcome(
        self,
        action: str,
        reviews: tuple[PendingReviewItem, ...],
        outcomes: list[PendingActionOutcome],
    ) -> PendingBulkOutcome:
        confirm = action in {"approve", "confirm"}
        ok = all(outcome.ok for outcome in outcomes)
        verb = "Approved" if confirm and ok else "Processed" if confirm else "Rejected"
        lines = [f"{verb} {len(reviews)} pending item(s):"]
        for index, outcome in enumerate(outcomes, start=1):
            lines.append(f"{index}. {outcome.message}")
            for item in outcome.items:
                lines.append(
                    f"   [{item.index}] {item.proposal_id} {item.operation}: "
                    f"{item.status} — {item.message}"
                )
        message = "\n".join(lines)
        self.status_note = message
        hud_focus: HudFocus | None = None
        for outcome in outcomes:
            if outcome.hud_focus is not None:
                hud_focus = outcome.hud_focus
        return PendingBulkOutcome(
            action=action,
            ok=ok,
            message=message,
            outcomes=tuple(outcomes),
            hud_focus=hud_focus,
        )

    def _bulk_pending_reviews(
        self,
        reviews: tuple[PendingReviewItem, ...],
        *,
        action: str,
    ) -> PendingBulkOutcome:
        if not reviews:
            return PendingBulkOutcome(
                action=action,
                ok=True,
                message="No pending approvals to process.",
            )
        confirm = action in {"approve", "confirm"}
        if confirm and len(reviews) > 1:
            return self._bulk_confirm_reviews(reviews, action=action)
        outcomes: list[PendingActionOutcome] = []
        hud_focus: HudFocus | None = None
        for review in reviews:
            try:
                if review.kind is PendingReviewKind.PROPOSAL:
                    if review.proposal_id is None:
                        raise SessionError("Pending proposal has no proposal id.")
                    outcome = (
                        self.confirm_pending_proposal(review.proposal_id)
                        if confirm
                        else self.reject_pending_proposal(review.proposal_id)
                    )
                elif review.kind is PendingReviewKind.GROUP:
                    if review.group_id is None:
                        raise SessionError("Pending group has no group id.")
                    outcome = (
                        self.confirm_pending_group(review.group_id)
                        if confirm
                        else self.reject_pending_group(review.group_id)
                    )
                else:
                    raise SessionError("Pending review cannot be processed in bulk.")
            except SessionError as exc:
                outcome = PendingActionOutcome(
                    review_id=review.review_id,
                    kind=review.kind,
                    action="confirm" if confirm else "reject",
                    status=PendingActionStatus.FAILED,
                    ok=False,
                    message=str(exc),
                    proposal_id=review.proposal_id,
                    group_id=review.group_id,
                )
            outcomes.append(outcome)
            if outcome.hud_focus is not None:
                hud_focus = outcome.hud_focus
        ok = all(outcome.ok for outcome in outcomes)
        verb = "Approved" if confirm else "Rejected"
        lines = [f"{verb} {len(outcomes)} pending item(s):"]
        for index, outcome in enumerate(outcomes, start=1):
            identifier = outcome.group_id or outcome.proposal_id or outcome.review_id
            lines.append(f"{index}. {outcome.message}")
            del identifier
        message = "\n".join(lines)
        self.status_note = message
        return PendingBulkOutcome(
            action=action,
            ok=ok,
            message=message,
            outcomes=tuple(outcomes),
            hud_focus=hud_focus,
        )

    def confirm_all_pending(self) -> PendingBulkOutcome:
        """Confirm every currently pending proposal/group in deterministic order."""
        return self._bulk_pending_reviews(self.pending_reviews(), action="confirm")

    def reject_all_pending(self) -> PendingBulkOutcome:
        """Reject every currently pending proposal/group without changing state."""
        return self._bulk_pending_reviews(self.pending_reviews(), action="reject")

    def confirm_pending_proposal(self, proposal_id: str) -> PendingActionOutcome:
        """Explicitly confirm a single pending proposal via ProposalClient handler."""

        client = self._require_client()
        if proposal_id in self._dismissed_proposal_ids:
            raise SessionError(f"Proposal {proposal_id!r} was already rejected/dismissed.")
        previous_version = self._require_tournament().state_version
        try:
            execution = client.execute(proposal_id, handler=_ApproveProposalHandler())
        except StaleProposalError as error:
            return self._stale_proposal_outcome(proposal_id, error, previous_version)
        except (ApplicationError, DomainError, ValueError) as error:
            message = f"Could not confirm proposal {proposal_id}: {error}"
            self._sync_snapshot(message)
            return PendingActionOutcome(
                review_id=f"{PendingReviewKind.PROPOSAL.value}:{proposal_id}",
                kind=PendingReviewKind.PROPOSAL,
                action="confirm",
                status=PendingActionStatus.FAILED,
                ok=False,
                message=message,
                proposal_id=proposal_id,
                state_version=(
                    self._tournament.state_version if self._tournament is not None else None
                ),
                previous_version=previous_version,
                error_type=f"{type(error).__module__}.{type(error).__qualname__}",
                error_category="application_error",
            )
        actor = execution.audit_entry.actor if execution.audit_entry is not None else None
        source = execution.audit_entry.source if execution.audit_entry is not None else None
        hud_focus: HudFocus | None = None
        try:
            proposal = client.get_proposal(proposal_id)
            hud_focus = hud_focus_for_operation(proposal.operation, proposal.arguments)
        except ApplicationError:
            hud_focus = None
        if execution.already_executed:
            status = PendingActionStatus.ALREADY_EXECUTED
            message = (
                f"Proposal {proposal_id} ({execution.operation}) was already executed at "
                f"v{execution.state_version}; no changes applied."
            )
        else:
            status = PendingActionStatus.EXECUTED
            attribution = ""
            if actor is not None and source is not None:
                attribution = (
                    f" (actor {actor.display_name} [{actor.identifier}], source {source.value})"
                )
            message = (
                f"Confirmed proposal {proposal_id} ({execution.operation}) at "
                f"v{execution.state_version}{attribution}."
            )
        self._apply_snapshot(execution.tournament, message)
        return PendingActionOutcome(
            review_id=f"{PendingReviewKind.PROPOSAL.value}:{proposal_id}",
            kind=PendingReviewKind.PROPOSAL,
            action="confirm",
            status=status,
            ok=True,
            message=message,
            proposal_id=proposal_id,
            state_version=execution.state_version,
            previous_version=previous_version,
            execution=execution,
            hud_focus=hud_focus,
        )

    def confirm_pending_group(self, group_id: str) -> PendingActionOutcome:
        """Explicitly confirm all accepted items in a pending E7.1 group in order."""

        client = self._require_client()
        if group_id in self._dismissed_group_ids:
            raise SessionError(f"Proposal group {group_id!r} was already rejected/dismissed.")
        previous_version = self._require_tournament().state_version
        hud_focus: HudFocus | None = None
        try:
            pending_group = client.get_group(group_id)
            for item in pending_group.items:
                candidate_focus = hud_focus_for_operation(item.operation, item.arguments)
                if candidate_focus is not None:
                    hud_focus = candidate_focus
        except ApplicationError:
            hud_focus = None
        try:
            result = client.execute_group(group_id, handler=_ApproveGroupHandler())
        except StaleProposalError as error:
            message = f"Proposal group {group_id} is stale; no changes applied. {error}"
            self._sync_snapshot(message)
            return PendingActionOutcome(
                review_id=f"{PendingReviewKind.GROUP.value}:{group_id}",
                kind=PendingReviewKind.GROUP,
                action="confirm",
                status=PendingActionStatus.STALE,
                ok=False,
                message=message,
                group_id=group_id,
                state_version=(
                    self._tournament.state_version if self._tournament is not None else None
                ),
                previous_version=previous_version,
                error_type=f"{type(error).__module__}.{type(error).__qualname__}",
                error_category="state_conflict",
            )
        except (ApplicationError, DomainError, ValueError) as error:
            message = f"Could not confirm proposal group {group_id}: {error}"
            self._sync_snapshot(message)
            return PendingActionOutcome(
                review_id=f"{PendingReviewKind.GROUP.value}:{group_id}",
                kind=PendingReviewKind.GROUP,
                action="confirm",
                status=PendingActionStatus.FAILED,
                ok=False,
                message=message,
                group_id=group_id,
                state_version=(
                    self._tournament.state_version if self._tournament is not None else None
                ),
                previous_version=previous_version,
                error_type=f"{type(error).__module__}.{type(error).__qualname__}",
                error_category="application_error",
            )
        item_results = tuple(self._action_item_result(item) for item in result.items)
        failure_reviews = tuple(_failure_review(failure) for failure in result.failures)
        executed_count = sum(
            1 for item in result.items if item.status is ProposalGroupItemExecutionStatus.EXECUTED
        )
        already_count = sum(
            1
            for item in result.items
            if item.status is ProposalGroupItemExecutionStatus.ALREADY_EXECUTED
        )
        stale_count = sum(
            1 for item in result.items if item.status is ProposalGroupItemExecutionStatus.STALE
        )
        failed_count = sum(
            1 for item in result.items if item.status is ProposalGroupItemExecutionStatus.FAILED
        )
        planning_failures = len(result.planning_failures)
        if result.ok:
            status = (
                PendingActionStatus.ALREADY_EXECUTED
                if result.already_executed
                else PendingActionStatus.EXECUTED
            )
            ok = True
        elif any(item.ok for item in result.items):
            status = PendingActionStatus.PARTIAL
            ok = False
        elif result.items and all(item.stale for item in result.items):
            status = PendingActionStatus.STALE
            ok = False
        else:
            status = PendingActionStatus.FAILED
            ok = False
        state_version = (
            result.state_version
            if result.state_version is not None
            else (self._tournament.state_version if self._tournament is not None else None)
        )
        message = (
            f"Group {group_id}: {executed_count} executed, {already_count} already executed, "
            f"{stale_count} stale, {failed_count} failed, {planning_failures} planning "
            f"failure(s)."
        )
        if result.tournament is not None:
            self._apply_snapshot(result.tournament, message)
        else:
            self._sync_snapshot(message)
        return PendingActionOutcome(
            review_id=f"{PendingReviewKind.GROUP.value}:{group_id}",
            kind=PendingReviewKind.GROUP,
            action="confirm",
            status=status,
            ok=ok,
            message=message,
            group_id=group_id,
            state_version=state_version,
            previous_version=previous_version,
            group_execution=result,
            items=item_results,
            failures=failure_reviews,
            error_type=(
                None if ok else "dornkirk.application.proposals.ProposalGroupExecutionResult"
            ),
            error_category=(
                None
                if ok
                else ("partial" if status is PendingActionStatus.PARTIAL else status.value)
            ),
            hud_focus=hud_focus if ok else None,
        )

    def reject_pending_proposal(self, proposal_id: str) -> PendingActionOutcome:
        """Reject/dismiss a pending proposal without execution or mutation."""

        client = self._require_client()
        try:
            proposal = client.get_proposal(proposal_id)
        except ApplicationError as error:
            raise SessionError(f"Unknown pending proposal {proposal_id!r}: {error}") from error
        current_version = self._require_tournament().state_version
        execution = client.get_proposal_execution(proposal_id)
        if execution is not None:
            message = (
                f"Proposal {proposal_id} was already executed at v{execution.state_version}; "
                "it cannot be rejected."
            )
            self.status_note = message
            return PendingActionOutcome(
                review_id=f"{PendingReviewKind.PROPOSAL.value}:{proposal_id}",
                kind=PendingReviewKind.PROPOSAL,
                action="reject",
                status=PendingActionStatus.ALREADY_EXECUTED,
                ok=False,
                message=message,
                proposal_id=proposal_id,
                state_version=current_version,
                previous_version=current_version,
            )
        self._dismissed_proposal_ids.add(proposal_id)
        message = (
            f"Rejected proposal {proposal_id} ({proposal.operation}); no state, version, "
            f"or audit changes (v{current_version})."
        )
        self.status_note = message
        return PendingActionOutcome(
            review_id=f"{PendingReviewKind.PROPOSAL.value}:{proposal_id}",
            kind=PendingReviewKind.PROPOSAL,
            action="reject",
            status=PendingActionStatus.REJECTED,
            ok=True,
            message=message,
            proposal_id=proposal_id,
            state_version=current_version,
            previous_version=current_version,
        )

    def reject_pending_group(self, group_id: str) -> PendingActionOutcome:
        """Reject/dismiss a pending proposal group without execution or mutation."""

        client = self._require_client()
        try:
            group = client.get_group(group_id)
        except ApplicationError as error:
            raise SessionError(f"Unknown pending group {group_id!r}: {error}") from error
        current_version = self._require_tournament().state_version
        if client.is_group_executed(group_id):
            message = (
                f"Proposal group {group_id} has already executed all accepted items; "
                "it cannot be rejected."
            )
            self.status_note = message
            return PendingActionOutcome(
                review_id=f"{PendingReviewKind.GROUP.value}:{group_id}",
                kind=PendingReviewKind.GROUP,
                action="reject",
                status=PendingActionStatus.ALREADY_EXECUTED,
                ok=False,
                message=message,
                group_id=group_id,
                state_version=current_version,
                previous_version=current_version,
            )
        self._dismissed_group_ids.add(group_id)
        message = (
            f"Rejected proposal group {group_id} ({len(group.items)} accepted item(s)); "
            f"no state, version, or audit changes (v{current_version})."
        )
        self.status_note = message
        return PendingActionOutcome(
            review_id=f"{PendingReviewKind.GROUP.value}:{group_id}",
            kind=PendingReviewKind.GROUP,
            action="reject",
            status=PendingActionStatus.REJECTED,
            ok=True,
            message=message,
            group_id=group_id,
            state_version=current_version,
            previous_version=current_version,
        )


__all__ = [
    "ASSISTANT_ACTOR",
    "ASSISTANT_CONTEXT",
    "TUI_ACTOR",
    "TUI_CONTEXT",
    "VIEW_NAMES",
    "AmbiguousPlayerChoice",
    "ArtifactOpenResult",
    "AssistantGateway",
    "AssistantScope",
    "AssistantStatus",
    "BoardRow",
    "ConversationClarificationView",
    "ConversationPendingNotification",
    "ConversationQueryArtifact",
    "ConversationTurn",
    "ConversationTurnError",
    "DisconnectedAssistant",
    "DivisionView",
    "HudFocus",
    "PairingView",
    "PendingActionItemResult",
    "PendingActionOutcome",
    "PendingActionStatus",
    "PendingBulkOutcome",
    "PendingFailureReview",
    "PendingGroupItemReview",
    "PendingReviewItem",
    "PendingReviewKind",
    "PlayerCandidateChoice",
    "PlayerEntry",
    "PlayerRegistrationPlan",
    "RefreshResult",
    "ResultsView",
    "RosterRow",
    "RosterView",
    "RoundChoice",
    "RoundResultRow",
    "ScoreBoard",
    "ScoreEntryView",
    "ScoreMutationResult",
    "SessionError",
    "SessionHeader",
    "StandaloneRow",
    "StandingRowView",
    "StandingsView",
    "TournamentSession",
    "hud_focus_for_operation",
    "parse_player_lines",
]
