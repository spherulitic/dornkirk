"""Optional Textual TUI shell for Dornkirk (``dornkirk[tui]``).

The package entry point is ``python -m dornkirk.tui``. Importing this package
or :mod:`dornkirk.tui.session` does not import Textual; the optional dependency
is loaded lazily only when the interactive app is launched. The UI-agnostic
session/controller owns repository lifecycle and talks only to public
application APIs.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from dornkirk.tui.session import (
    ASSISTANT_ACTOR,
    ASSISTANT_CONTEXT,
    TUI_ACTOR,
    TUI_CONTEXT,
    VIEW_NAMES,
    AmbiguousPlayerChoice,
    ArtifactOpenResult,
    AssistantGateway,
    AssistantScope,
    AssistantStatus,
    BoardRow,
    ConversationClarificationView,
    ConversationGeneratedArtifact,
    ConversationPendingNotification,
    ConversationQueryArtifact,
    ConversationTurn,
    ConversationTurnError,
    DisconnectedAssistant,
    DivisionView,
    HudFocus,
    PairingView,
    PendingActionItemResult,
    PendingActionOutcome,
    PendingActionStatus,
    PendingBulkOutcome,
    PendingFailureReview,
    PendingGroupItemReview,
    PendingReviewItem,
    PendingReviewKind,
    PlayerCandidateChoice,
    PlayerEntry,
    PlayerRegistrationPlan,
    RefreshResult,
    ResultsView,
    RosterRow,
    RosterView,
    RoundChoice,
    RoundResultRow,
    ScoreBoard,
    ScoreEntryView,
    ScoreMutationResult,
    SessionError,
    SessionHeader,
    StandaloneRow,
    StandingRowView,
    StandingsView,
    TournamentSession,
    parse_player_lines,
)

EXIT_OK = 0
EXIT_ERROR = 1


def build_parser() -> argparse.ArgumentParser:
    """Build the stdlib argument parser for ``python -m dornkirk.tui``."""

    parser = argparse.ArgumentParser(
        prog="python -m dornkirk.tui",
        description=(
            "Launch the optional Textual tournament shell. Open an existing "
            "tournament .db path, or use --new to start on the create screen."
        ),
    )
    parser.add_argument(
        "path",
        nargs="?",
        help=("existing tournament .db path to open (or prefill on the create screen with --new)"),
    )
    parser.add_argument(
        "--new",
        "--create",
        dest="new",
        action="store_true",
        help="start on the create-new-tournament screen instead of opening a file",
    )
    parser.add_argument(
        "--artifacts",
        metavar="PATH",
        help=(
            "optional report/artifact path (HTML file or simulation run directory) "
            "to open externally with the system browser (b)"
        ),
    )
    parser.add_argument(
        "--artifact-dir",
        metavar="DIR",
        help=(
            "operator-authorized directory the assistant may write HTML reports into "
            "(overwrites matching generated files); overrides DORNKIRK_ARTIFACT_DIR"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Textual TUI and return a process exit code."""

    parser = build_parser()
    args = parser.parse_args(argv)
    path: str | None = args.path
    artifacts: str | None = args.artifacts
    artifact_dir: str | None = args.artifact_dir
    try:
        from dornkirk.tui.app import run_tui
    except ImportError as exc:
        print(
            "Error: the Textual TUI requires the optional 'tui' extra. "
            "Install it with `uv sync --extra tui` (or `pip install 'dornkirk[tui]'`). "
            f"({exc})",
            file=sys.stderr,
        )
        return EXIT_ERROR
    if args.new:
        return run_tui(
            path=path,
            create_new=True,
            artifact_hint=artifacts,
            artifact_dir=artifact_dir,
        )
    if path is not None:
        return run_tui(
            path=path,
            create_new=False,
            artifact_hint=artifacts,
            artifact_dir=artifact_dir,
        )
    return run_tui(create_new=False, artifact_hint=artifacts, artifact_dir=artifact_dir)


__all__ = [
    "ASSISTANT_ACTOR",
    "ASSISTANT_CONTEXT",
    "EXIT_ERROR",
    "EXIT_OK",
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
    "ConversationGeneratedArtifact",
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
    "build_parser",
    "main",
    "parse_player_lines",
]
