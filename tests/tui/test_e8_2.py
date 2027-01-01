"""Controller and Textual tests for E8.2 score entry and pending review."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import DataTable, Input, Static

from dornkirk.application import (
    Actor,
    AuditEntry,
    ChangeSource,
    ConfirmationPolicy,
    OperationRequest,
    RecordGameResultInput,
    RemovePlayerInput,
    RequestContext,
    TournamentService,
)
from dornkirk.assistant import (
    FakeProvider,
)
from dornkirk.domain import Division, Player, Round, Tournament
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tui import (
    TUI_ACTOR,
    TUI_CONTEXT,
    PendingActionStatus,
    PendingReviewKind,
    SessionError,
    TournamentSession,
)
from dornkirk.tui.app import (
    DornkirkRootScreen,
    DornkirkTuiApp,
    PendingReviewScreen,
    ScoreEntryScreen,
    ShellPane,
)
from tests.tui.helpers import (
    create_fast_score_fixture,
    create_zero_round_fixture,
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


def _division(tournament: Tournament, name: str = "Open") -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"missing division {name!r}")


def _player(division: Division, name: str) -> Player:
    for player in division.players:
        if player.details.name == name:
            return player
    raise AssertionError(f"missing player {name!r}")


def _round(tournament: Tournament, number: int = 1) -> Round:
    for round_ in tournament.divisions[0].rounds:
        if round_.number == number:
            return round_
    raise AssertionError(f"missing round {number}")


def _record_request(
    division: Division,
    board_number: int,
    score_1: int,
    score_2: int,
    *,
    round_number: int = 1,
) -> OperationRequest:
    return OperationRequest(
        "record_game_result",
        RecordGameResultInput(
            division_id=division.id,
            round_number=round_number,
            board_number=board_number,
            score_1=score_1,
            score_2=score_2,
        ),
    )


def _assistant_pending_proposal(
    session: TournamentSession,
    division: Division,
    *,
    board_number: int = 1,
    score_1: int = 400,
    score_2: int = 350,
) -> tuple[FakeProvider, str]:
    provider = FakeProvider([])
    proposal = session.proposal_client.create_proposal(
        "record_game_result",
        RecordGameResultInput(
            division.id,
            1,
            board_number,
            score_1,
            score_2,
        ),
        context=ASSISTANT_CONTEXT,
    )
    return provider, proposal.proposal_id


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
    raise AssertionError(f"selector {selector!r} not found on screen stack")


# ---------------------------------------------------------------------------
# Controller/session tests (no Textual)
# ---------------------------------------------------------------------------


def test_controller_fast_score_entry_rapid_draws_negatives_refresh_and_attribution(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)
    session = TournamentSession()
    try:
        session.open_tournament(path)
        initial_version = session.tournament.state_version
        initial_audit_count = len(session.service.audit_history())
        view = session.score_entry_view()
        assert view.division_name == "Open"
        assert view.round_number == 1
        assert view.round_status == "in_progress"
        assert [board.board_number for board in view.boards] == [1, 2, 3]
        assert all(board.is_unresolved for board in view.boards)
        assert view.progress == "0/6 resolved"
        assert session.next_unresolved_board() == 1
        assert session.next_unresolved_board(after_board=1) == 2

        first = session.record_score(1, 450, 380)
        assert first.proposal_id
        assert first.operation == "record_game_result"
        assert first.previous_version == initial_version
        assert first.state_version == initial_version + 1
        assert first.version == first.state_version
        assert first.audit_entry is not None
        assert first.audit_entry.actor == TUI_ACTOR
        assert first.audit_entry.source is ChangeSource.HUMAN
        assert first.audit_entry.details_dict()["proposal_id"] == first.proposal_id
        assert session.header().state_version == initial_version + 1
        assert session.tournament.state_version == initial_version + 1
        board_one = session.score_board(1)
        assert board_one is not None
        assert board_one.is_game
        assert (board_one.score_1, board_one.score_2) == (450, 380)
        assert "1 Alice 450 - 380 2 Bob" in board_one.outcome_text
        assert session.next_unresolved_board(after_board=1) == 2

        second = session.record_score(2, 0, 0)
        assert second.state_version == initial_version + 2
        board_two = session.score_board(2)
        assert board_two is not None
        assert (board_two.score_1, board_two.score_2) == (0, 0)
        assert session.next_unresolved_board(after_board=2) == 3

        third = session.record_score(3, -25, 40)
        assert third.state_version == initial_version + 3
        board_three = session.score_board(3)
        assert board_three is not None
        assert (board_three.score_1, board_three.score_2) == (-25, 40)
        assert session.next_unresolved_board() is None
        assert session.score_entry_view().progress == "6/6 resolved"
        results = session.results_view()
        assert results.rows[0].progress == "6/6 resolved"
        assert "5 Eve -25 - 40 6 Frank" in results.rows[0].results

        history = session.service.audit_history()
        assert len(history) == initial_audit_count + 3
        last_three = history[-3:]
        assert [entry.operation for entry in last_three] == [
            "result.game.record",
            "result.game.record",
            "result.game.record",
        ]
        assert all(entry.actor == TUI_ACTOR for entry in last_three)
        assert all(entry.source is ChangeSource.HUMAN for entry in last_three)
        assert [entry.details_dict()["proposal_id"] for entry in last_three] == [
            first.proposal_id,
            second.proposal_id,
            third.proposal_id,
        ]
    finally:
        session.close()


def test_controller_score_domain_errors_preserve_state_version_audit_and_pending(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)
    session = TournamentSession()
    try:
        session.open_tournament(path)
        session.record_score(1, 400, 350)
        snapshot = session.tournament
        history = session.service.audit_history()
        version = snapshot.state_version

        with pytest.raises(SessionError, match="already has an outcome"):
            session.record_score(1, 100, 90)
        assert session.tournament == snapshot
        assert session.service.audit_history() == history
        assert session.header().state_version == version
        assert session.pending_reviews() == ()

        with pytest.raises(SessionError, match=r"Board 99|board 99"):
            session.record_score(99, 100, 90)
        assert session.tournament == snapshot
        assert session.service.audit_history() == history
        assert session.header().state_version == version
        assert session.pending_reviews() == ()

        with pytest.raises(SessionError, match="has no round 9"):
            session.record_score(2, 100, 90, round_number=9)
        assert session.tournament == snapshot
        assert session.service.audit_history() == history
    finally:
        session.close()


def test_controller_corrections_no_show_spreads_errors_and_attribution(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)
    session = TournamentSession()
    try:
        session.open_tournament(path)
        recorded = session.record_score(1, 450, 350)
        snapshot_before_correction = session.tournament
        with pytest.raises(SessionError, match="explicit confirmation handler"):
            session.correct_score(1, 470, 360)
        assert session.tournament == snapshot_before_correction
        correction_review = session.pending_reviews()[0]
        assert correction_review.operation == "correct_game_result"
        assert correction_review.source == "human"
        assert correction_review.confirmation_policy == "confirm"
        correction_outcome = session.confirm_pending_proposal(correction_review.proposal_id or "")
        assert correction_outcome.ok
        assert correction_outcome.execution is not None
        corrected = correction_outcome.execution
        assert corrected.operation == "correct_game_result"
        assert corrected.state_version == recorded.state_version + 1
        assert corrected.audit_entry is not None
        assert corrected.audit_entry.operation == "result.game.correct"
        assert corrected.audit_entry.actor == TUI_ACTOR
        assert corrected.audit_entry.source is ChangeSource.HUMAN
        assert corrected.audit_entry.details_dict()["proposal_id"] == corrected.proposal_id
        board_one = session.score_board(1)
        assert board_one is not None
        assert (board_one.score_1, board_one.score_2) == (470, 360)

        board_two = session.score_board(2)
        assert board_two is not None
        snapshot = session.tournament
        history = session.service.audit_history()
        with pytest.raises(SessionError, match="must be one of the players"):
            session.record_no_show(2, board_one.player_1_id)
        assert session.tournament == snapshot
        assert session.service.audit_history() == history

        no_show = session.record_no_show(2, board_two.player_2_id)
        assert no_show.operation == "record_no_show"
        assert no_show.audit_entry is not None
        assert no_show.audit_entry.operation == "result.no_show.record"
        assert no_show.audit_entry.details_dict()["proposal_id"] == no_show.proposal_id
        board_two_after = session.score_board(2)
        assert board_two_after is not None
        assert board_two_after.is_bye_forfeit
        assert board_two_after.bye_player_id == board_two.player_1_id
        assert (board_two_after.bye_spread, board_two_after.forfeit_spread) == (100, -100)
        assert "Bye: 3 Cara (+100)" in board_two_after.outcome_text
        assert "Forfeit: 4 Dan (-100)" in board_two_after.outcome_text

        board_three = session.score_board(3)
        assert board_three is not None
        no_show_override = session.record_no_show(
            3,
            board_three.player_2_id,
            bye_spread=80,
            forfeit_spread=-90,
        )
        assert no_show_override.state_version == no_show.state_version + 1
        board_three_after = session.score_board(3)
        assert board_three_after is not None
        assert (board_three_after.bye_spread, board_three_after.forfeit_spread) == (
            80,
            -90,
        )
        with pytest.raises(SessionError, match="explicit confirmation handler"):
            session.correct_no_show_spread(
                3,
                bye_spread=75,
                forfeit_spread=-95,
            )
        spread_review = session.pending_reviews()[0]
        assert spread_review.operation == "correct_bye_forfeit_spread"
        assert spread_review.confirmation_policy == "confirm"
        spread_outcome = session.confirm_pending_proposal(spread_review.proposal_id or "")
        assert spread_outcome.ok and spread_outcome.execution is not None
        spread_fix = spread_outcome.execution
        assert spread_fix.operation == "correct_bye_forfeit_spread"
        assert spread_fix.audit_entry is not None
        assert spread_fix.audit_entry.operation == "result.bye_forfeit.correct_spread"
        assert spread_fix.audit_entry.source is ChangeSource.HUMAN
        assert spread_fix.audit_entry.details_dict()["proposal_id"] == spread_fix.proposal_id
        board_three_final = session.score_board(3)
        assert board_three_final is not None
        assert (board_three_final.bye_spread, board_three_final.forfeit_spread) == (
            75,
            -95,
        )
    finally:
        session.close()


def test_controller_pending_single_review_confirm_assistant_attribution_offline(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)
    session = TournamentSession()
    try:
        session.open_tournament(path)
        division = _division(session.tournament)
        snapshot = session.tournament
        history_before = session.service.audit_history()
        provider, proposal_id = _assistant_pending_proposal(session, division)
        assert session.tournament == snapshot
        assert session.service.audit_history() == history_before
        requests_before = len(provider.requests)

        reviews = session.pending_reviews()
        assert len(reviews) == 1
        review = reviews[0]
        assert review.kind is PendingReviewKind.PROPOSAL
        assert review.review_id == f"proposal:{proposal_id}"
        assert review.proposal_id == proposal_id
        assert review.group_id is None
        assert review.operation == "record_game_result"
        assert review.operations == ("record_game_result",)
        assert review.actor_id == "assistant"
        assert review.actor_name == "Dornkirk Assistant"
        assert review.source == "assistant"
        assert review.confirmation_policy == "none"
        assert review.base_state_version == snapshot.state_version
        assert review.target_state_version == snapshot.state_version + 1
        assert review.is_stale is False
        assert review.stale_reason is None
        assert "Division: Open" in review.resolved
        assert "Round: 1" in review.resolved
        assert "Board 1: 1 Alice vs 2 Bob" in review.resolved
        assert "Score: 400 - 350" in review.resolved
        arguments = dict(review.arguments)
        assert arguments["board_number"] == "1"
        assert arguments["score_1"] == "400"
        assert arguments["score_2"] == "350"
        details = dict(review.change_details)
        assert "board_number" in details
        assert details["board_number"] == "1"

        outcome = session.confirm_pending_proposal(proposal_id)
        assert outcome.status is PendingActionStatus.EXECUTED
        assert outcome.ok is True
        assert outcome.proposal_id == proposal_id
        assert outcome.state_version == snapshot.state_version + 1
        assert outcome.previous_version == snapshot.state_version
        assert outcome.execution is not None
        assert outcome.execution.already_executed is False

        history = session.service.audit_history()
        assert len(history) == len(history_before) + 1
        entry = history[-1]
        assert entry.actor == Actor("assistant", "Dornkirk Assistant")
        assert entry.source is ChangeSource.ASSISTANT
        assert entry.operation == "result.game.record"
        assert entry.details_dict()["proposal_id"] == proposal_id
        assert session.header().state_version == snapshot.state_version + 1
        assert session.pending_reviews() == ()
        assert len(provider.requests) == requests_before
        board_one = session.score_board(1)
        assert board_one is not None
        assert (board_one.score_1, board_one.score_2) == (400, 350)
    finally:
        session.close()


def test_controller_pending_reject_no_mutation_and_stale_single_group_no_writes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)
    session = TournamentSession()
    try:
        session.open_tournament(path)
        division = _division(session.tournament)
        snapshot = session.tournament
        history_before = session.service.audit_history()

        dismissed = session.proposal_client.create_proposal(
            "record_game_result",
            RecordGameResultInput(division.id, 1, 1, 400, 350),
            context=ASSISTANT_CONTEXT,
        )
        reject_outcome = session.reject_pending_proposal(dismissed.proposal_id)
        assert reject_outcome.status is PendingActionStatus.REJECTED
        assert reject_outcome.ok is True
        assert "no state, version, or audit changes" in reject_outcome.message
        assert session.tournament == snapshot
        assert session.service.get_tournament() == snapshot
        assert session.service.audit_history() == history_before
        assert session.pending_reviews() == ()

        stale_single = session.proposal_client.create_proposal(
            "record_game_result",
            RecordGameResultInput(division.id, 1, 2, 410, 390),
            context=ASSISTANT_CONTEXT,
        )
        base_group = session.proposal_client.create_group(
            [_record_request(division, 3, 420, 380)],
            context=ASSISTANT_CONTEXT,
        )
        assert len(session.pending_reviews()) == 2

        with SqliteTournamentRepository.open(path) as repository:
            external = TournamentService(repository)
            external.record_game_result(
                division.id,
                1,
                1,
                500,
                300,
                context=RequestContext(
                    Actor("external-director", "External Director"),
                    ChangeSource.HUMAN,
                ),
            )
        external_state, external_history = _read_state(path)
        external_version = external_state.state_version

        reviews = session.pending_reviews()
        assert len(reviews) == 2
        assert all(review.is_stale for review in reviews)
        assert all(review.stale_reason and "v" in review.stale_reason for review in reviews)
        stale_review = next(
            review for review in reviews if review.kind is PendingReviewKind.PROPOSAL
        )
        group_review = next(review for review in reviews if review.kind is PendingReviewKind.GROUP)
        assert stale_review.proposal_id == stale_single.proposal_id
        assert group_review.group_id == base_group.group_id
        assert [item.status for item in group_review.items] == ["stale"]

        stale_outcome = session.confirm_pending_proposal(stale_single.proposal_id)
        assert stale_outcome.status is PendingActionStatus.STALE
        assert stale_outcome.ok is False
        assert "stale" in stale_outcome.message.lower()
        assert "no changes" in stale_outcome.message.lower()
        assert session.service.get_tournament() == external_state
        assert session.service.audit_history() == external_history
        assert session.header().state_version == external_version

        group_outcome = session.confirm_pending_group(base_group.group_id)
        assert group_outcome.status is PendingActionStatus.STALE
        assert group_outcome.ok is False
        assert group_outcome.items[0].status == "stale"
        assert group_outcome.failures
        assert group_outcome.failures[0].category == "state_conflict"
        assert session.service.get_tournament() == external_state
        assert session.service.audit_history() == external_history
        assert session.header().state_version == external_version

        # Still inspectable and rejectable after stale confirmation attempts.
        assert len(session.pending_reviews()) == 2
        rejected_stale = session.reject_pending_proposal(stale_single.proposal_id)
        assert rejected_stale.status is PendingActionStatus.REJECTED
        rejected_group = session.reject_pending_group(base_group.group_id)
        assert rejected_group.status is PendingActionStatus.REJECTED
        assert session.pending_reviews() == ()
        assert session.service.get_tournament() == external_state
        assert session.service.audit_history() == external_history
    finally:
        session.close()


def test_controller_group_confirm_partial_planning_failure_and_assistant_metadata(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)
    session = TournamentSession()
    try:
        session.open_tournament(path)
        division = _division(session.tournament)
        initial_version = session.tournament.state_version
        group = session.proposal_client.create_group(
            [
                _record_request(division, 1, 410, 390),
                _record_request(division, 99, 1, 1),
                _record_request(division, 2, 0, 0),
            ],
            context=ASSISTANT_CONTEXT,
        )
        assert group.confirmation_policy is ConfirmationPolicy.NONE
        assert len(group.items) == 2
        assert len(group.failures) == 1
        assert [item.proposal_id for item in group.items] == [
            group.items[0].proposal_id,
            group.items[1].proposal_id,
        ]

        reviews = session.pending_reviews()
        assert len(reviews) == 1
        review = reviews[0]
        assert review.kind is PendingReviewKind.GROUP
        assert review.group_id == group.group_id
        assert review.operation == "proposal_group"
        assert review.operations == ("record_game_result", "record_game_result")
        assert review.actor_id == "assistant"
        assert review.source == "assistant"
        assert review.confirmation_policy == "none"
        assert review.base_state_version == initial_version
        assert review.target_state_version == initial_version + 2
        assert review.is_stale is False
        assert len(review.items) == 2
        assert [item.index for item in review.items] == [0, 2]
        assert all(item.status == "pending" for item in review.items)
        assert "Board 1: 1 Alice vs 2 Bob" in review.items[0].resolved
        assert "Score: 410 - 390" in review.items[0].resolved
        assert "Board 2: 3 Cara vs 4 Dan" in review.items[1].resolved
        assert "Score: 0 - 0" in review.items[1].resolved
        assert len(review.failures) == 1
        failure = review.failures[0]
        assert failure.index == 1
        assert failure.operation == "record_game_result"
        assert failure.error_name == "BoardNotFoundError"
        assert failure.category == "not_found"
        assert "99" in failure.message
        assert ("board_number", "99") in failure.context
        assert ("board_number", "99") in failure.arguments
        assert review.resolved

        outcome = session.confirm_pending_group(group.group_id)
        assert outcome.status is PendingActionStatus.PARTIAL
        assert outcome.ok is False
        assert outcome.group_id == group.group_id
        assert outcome.state_version == initial_version + 2
        assert outcome.previous_version == initial_version
        assert [item.status for item in outcome.items] == ["executed", "executed"]
        assert [item.state_version for item in outcome.items] == [
            initial_version + 1,
            initial_version + 2,
        ]
        assert [item.proposal_id for item in outcome.items] == [
            group.items[0].proposal_id,
            group.items[1].proposal_id,
        ]
        assert outcome.group_execution is not None
        assert len(outcome.group_execution.planning_failures) == 1
        assert len(outcome.failures) == 1
        assert outcome.failures[0].error_name == "BoardNotFoundError"

        history = session.service.audit_history()
        last_two = history[-2:]
        assert [entry.operation for entry in last_two] == [
            "result.game.record",
            "result.game.record",
        ]
        assert all(entry.source is ChangeSource.ASSISTANT for entry in last_two)
        assert all(entry.actor == Actor("assistant", "Dornkirk Assistant") for entry in last_two)
        first_details = last_two[0].details_dict()
        second_details = last_two[1].details_dict()
        assert first_details["proposal_id"] == group.items[0].proposal_id
        assert second_details["proposal_id"] == group.items[1].proposal_id
        assert first_details["group_id"] == group.group_id
        assert second_details["group_id"] == group.group_id
        assert first_details["group_item_index"] == 0
        assert second_details["group_item_index"] == 2
        assert session.pending_reviews() == ()
        assert session.header().state_version == initial_version + 2
    finally:
        session.close()


def test_controller_confirmation_policy_confirm_single_and_group_require_explicit_review(
    tmp_path: Path,
) -> None:
    first_path = tmp_path / "setup-single.db"
    create_zero_round_fixture(first_path)
    session = TournamentSession()
    try:
        session.open_tournament(first_path)
        division = _division(session.tournament, "Solo")
        player = _player(division, "Solo Player")
        proposal = session.proposal_client.create_proposal(
            "remove_player",
            RemovePlayerInput(player_id=player.id),
            context=TUI_CONTEXT,
        )
        assert proposal.confirmation_policy is ConfirmationPolicy.CONFIRM
        review = session.pending_reviews()[0]
        assert review.confirmation_policy == "confirm"
        assert any("Solo Player" in line for line in review.resolved)
        snapshot = session.tournament
        history_before = session.service.audit_history()
        rejected = session.reject_pending_proposal(proposal.proposal_id)
        assert rejected.status is PendingActionStatus.REJECTED
        assert session.tournament == snapshot
        assert session.service.audit_history() == history_before

        confirmed_proposal = session.proposal_client.create_proposal(
            "remove_player",
            RemovePlayerInput(player_id=player.id),
            context=TUI_CONTEXT,
        )
        confirmed = session.confirm_pending_proposal(confirmed_proposal.proposal_id)
        assert confirmed.status is PendingActionStatus.EXECUTED
        assert confirmed.ok is True
        assert confirmed.execution is not None
        assert confirmed.execution.audit_entry is not None
        assert confirmed.execution.audit_entry.source is ChangeSource.HUMAN
        assert confirmed.execution.audit_entry.actor == TUI_ACTOR
        assert (
            confirmed.execution.audit_entry.details_dict()["proposal_id"]
            == confirmed_proposal.proposal_id
        )
        assert session.tournament.divisions[0].players == ()
    finally:
        session.close()

    second_path = tmp_path / "setup-group.db"
    create_zero_round_fixture(second_path)
    session = TournamentSession()
    try:
        session.open_tournament(second_path)
        division = _division(session.tournament, "Solo")
        player = _player(division, "Solo Player")
        group = session.proposal_client.create_group(
            [
                OperationRequest(
                    "remove_player",
                    RemovePlayerInput(player_id=player.id),
                )
            ],
            context=ASSISTANT_CONTEXT,
        )
        assert group.confirmation_policy is ConfirmationPolicy.CONFIRM
        review = session.pending_reviews()[0]
        assert review.kind is PendingReviewKind.GROUP
        assert review.confirmation_policy == "confirm"
        outcome = session.confirm_pending_group(group.group_id)
        assert outcome.status is PendingActionStatus.EXECUTED
        assert outcome.ok is True
        assert outcome.group_execution is not None
        entry = outcome.group_execution.items[0].audit_entry
        assert entry is not None
        assert entry.source is ChangeSource.ASSISTANT
        assert entry.details_dict()["group_id"] == group.group_id
        assert session.tournament.divisions[0].players == ()
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Textual pilot tests
# ---------------------------------------------------------------------------


def test_app_score_entry_rapid_advance_validation_correction_and_refresh(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)
    state_before, audit_before = _read_state(path)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            initial_version = app.session.tournament.state_version
            await _press(pilot, "e")
            assert isinstance(app.screen, ScoreEntryScreen)
            assert "board 1" in _text(app, "#score-board").lower()
            assert "1 Alice" in _text(app, "#score-board")
            assert "2 Bob" in _text(app, "#score-board")
            assert "unresolved" in _text(app, "#score-current")

            input_1 = app.screen.query_one("#score-input-1", Input)
            input_2 = app.screen.query_one("#score-input-2", Input)
            input_1.value = "not-a-number"
            input_2.value = "100"
            await _press(pilot, "enter")
            assert "must be an integer" in _text(app, "#score-message")
            assert input_1.value == "not-a-number"
            assert app.session.tournament.state_version == initial_version
            assert len(app.session.service.audit_history()) == len(audit_before)

            input_1.value = "450"
            input_2.value = "380"
            await _press(pilot, "enter")
            assert "Recorded board 1" in _text(app, "#score-message")
            assert "Next: board 2" in _text(app, "#score-message")
            assert "board 2" in _text(app, "#score-board").lower()
            assert "3 Cara" in _text(app, "#score-board")
            assert "4 Dan" in _text(app, "#score-board")
            assert isinstance(app.screen, ScoreEntryScreen)
            assert app.session.tournament.state_version == initial_version + 1
            recorded_board = app.session.score_board(1)
            assert recorded_board is not None
            assert recorded_board.score_1 == 450

            input_1 = app.screen.query_one("#score-input-1", Input)
            input_2 = app.screen.query_one("#score-input-2", Input)
            input_1.value = "0"
            input_2.value = "0"
            await _press(pilot, "enter")
            assert "Next: board 3" in _text(app, "#score-message")
            input_1 = app.screen.query_one("#score-input-1", Input)
            input_2 = app.screen.query_one("#score-input-2", Input)
            input_1.value = "-20"
            input_2.value = "35"
            await _press(pilot, "enter")
            assert "All boards resolved" in _text(app, "#score-message")
            assert isinstance(app.screen, ScoreEntryScreen)
            assert app.session.tournament.state_version == initial_version + 3
            board_three = app.session.score_board(3)
            assert board_three is not None
            assert (board_three.score_1, board_three.score_2) == (-20, 35)
            assert "Correct score for 5 Eve" in _text(app, "#score-label-1")
            assert app.screen.query_one("#score-input-1", Input).value == "-20"
            assert app.screen.query_one("#score-input-2", Input).value == "35"

            # Navigate to resolved board 1 and correct its scores.
            await _press(pilot, "f2")
            assert "board 2" in _text(app, "#score-board").lower()
            await _press(pilot, "f2")
            assert "board 1" in _text(app, "#score-board").lower()
            assert "Correct score for 1 Alice" in _text(app, "#score-label-1")
            assert app.screen.query_one("#score-input-1", Input).value == "450"
            assert app.screen.query_one("#score-input-2", Input).value == "380"
            app.screen.query_one("#score-input-1", Input).value = "460"
            app.screen.query_one("#score-input-2", Input).value = "390"
            await _press(pilot, "enter")
            assert "Open pending reviews (v)" in _text(app, "#score-message")
            assert app.session.tournament.state_version == initial_version + 3
            board_one = app.session.score_board(1)
            assert board_one is not None
            assert (board_one.score_1, board_one.score_2) == (450, 380)

            await _press(pilot, "escape")
            assert isinstance(app.screen, DornkirkRootScreen)
            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            assert "correct_game_result" in _text(app, "#pending-preview")
            await _press(pilot, "c")
            assert "Confirmed proposal" in _text(app, "#pending-result")
            await _press(pilot, "escape")
            assert isinstance(app.screen, DornkirkRootScreen)
            assert app.session.tournament.state_version == initial_version + 4
            board_one = app.session.score_board(1)
            assert board_one is not None
            assert (board_one.score_1, board_one.score_2) == (460, 390)
            history = app.session.service.audit_history()
            assert history[-1].operation == "result.game.correct"
            assert history[-1].source is ChangeSource.HUMAN
            assert history[-1].actor == TUI_ACTOR
            assert f"version: {initial_version + 4}" in _text(app, "#context-bar")

            # Enter from Pairings opens on the highlighted resolved board.
            await _press(pilot, "2")
            assert app.session.selected_round_number == 1
            shell = _shell(app)
            await _press(pilot, "down")
            assert shell.selected_board_number() == 2
            await _press(pilot, "s")
            assert isinstance(app.screen, ScoreEntryScreen)
            assert "board 2" in _text(app, "#score-board").lower()
            assert "Correct score for 3 Cara" in _text(app, "#score-label-1")
            await _press(pilot, "escape")

        assert not app.session.is_open

    asyncio.run(scenario())
    state_after, audit_after = _read_state(path)
    assert state_after.state_version == state_before.state_version + 4
    # The external verification includes the new audit entries only.
    assert len(audit_after) == len(audit_before) + 4
    assert audit_after[-1].source is ChangeSource.HUMAN


def test_app_score_entry_no_show_validation_optional_spreads_and_spread_correction(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            initial_version = app.session.tournament.state_version
            await _press(pilot, "e")
            await _press(pilot, "ctrl+n")
            absent_label = _text(app, "#noshow-absent-label")
            assert "1 Alice" in absent_label
            assert "2 Bob" in absent_label
            absent_input = app.screen.query_one("#noshow-absent-input", Input)
            absent_input.value = "3"
            await _press(pilot, "enter")
            assert "Absent player must be 1" in _text(app, "#score-message")
            assert app.session.tournament.state_version == initial_version

            absent_input = app.screen.query_one("#noshow-absent-input", Input)
            absent_input.value = "2"
            app.screen.query_one("#noshow-bye-input", Input).value = "80"
            app.screen.query_one("#noshow-forfeit-input", Input).value = "bad"
            await _press(pilot, "enter")
            assert "Forfeit spread must be an integer" in _text(app, "#score-message")
            assert app.session.tournament.state_version == initial_version

            app.screen.query_one("#noshow-forfeit-input", Input).value = "-90"
            await _press(pilot, "enter")
            assert "Recorded no-show on board 1" in _text(app, "#score-message")
            assert "Next: board 2" in _text(app, "#score-message")
            assert app.session.tournament.state_version == initial_version + 1
            board_one = app.session.score_board(1)
            assert board_one is not None
            assert board_one.is_bye_forfeit
            assert board_one.bye_player_id == board_one.player_1_id
            assert (board_one.bye_spread, board_one.forfeit_spread) == (80, -90)

            await _press(pilot, "f2")
            assert "board 1" in _text(app, "#score-board").lower()
            assert "Correct bye spread for 1 Alice" in _text(app, "#score-label-1")
            assert app.screen.query_one("#score-input-1", Input).value == "80"
            assert app.screen.query_one("#score-input-2", Input).value == "-90"
            app.screen.query_one("#score-input-1", Input).value = "75"
            await _press(pilot, "enter")
            assert "Open pending reviews (v)" in _text(app, "#score-message")
            assert app.session.tournament.state_version == initial_version + 1
            board_one = app.session.score_board(1)
            assert board_one is not None
            assert (board_one.bye_spread, board_one.forfeit_spread) == (80, -90)

            await _press(pilot, "escape")
            assert isinstance(app.screen, DornkirkRootScreen)
            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            assert "correct_bye_forfeit_spread" in _text(app, "#pending-preview")
            await _press(pilot, "c")
            assert "Confirmed proposal" in _text(app, "#pending-result")
            await _press(pilot, "escape")
            assert isinstance(app.screen, DornkirkRootScreen)
            assert app.session.tournament.state_version == initial_version + 2
            board_one = app.session.score_board(1)
            assert board_one is not None
            assert (board_one.bye_spread, board_one.forfeit_spread) == (75, -90)
            history = app.session.service.audit_history()
            assert history[-2].operation == "result.no_show.record"
            assert history[-1].operation == "result.bye_forfeit.correct_spread"
            assert all(entry.source is ChangeSource.HUMAN for entry in history[-2:])

    asyncio.run(scenario())


def test_app_pending_review_single_group_confirm_reject_and_no_provider_calls(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            session = app.session
            division = _division(session.tournament)
            provider, single_id = _assistant_pending_proposal(
                session,
                division,
                board_number=1,
            )
            requests_after_turn = len(provider.requests)
            other = session.proposal_client.create_proposal(
                "record_game_result",
                RecordGameResultInput(division.id, 1, 3, 420, 360),
                context=ASSISTANT_CONTEXT,
            )
            initial_version = session.tournament.state_version
            initial_audit_count = len(session.service.audit_history())

            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            assert "2 pending item(s)" in _text(app, "#pending-subtitle")
            rows = table_rows(app.screen.query_one("#pending-list", DataTable))
            assert len(rows) == 2
            assert rows[0][0] == "proposal"
            assert rows[0][3] == "Dornkirk Assistant"
            assert rows[0][4] == "assistant"
            assert rows[0][5] == "none"
            preview = _text(app, "#pending-preview")
            assert single_id in preview
            assert "record_game_result" in preview
            assert "Division: Open" in preview
            assert "Round: 1" in preview
            assert "Board 1: 1 Alice vs 2 Bob" in preview
            assert "Score: 400 - 350" in preview
            assert "Actor: Dornkirk Assistant" in preview
            assert "Source: assistant" in preview
            assert "Policy: none" in preview
            assert "Change details:" in preview
            assert "artifact" not in preview.lower()

            await _press(pilot, "c")
            assert "Confirmed proposal" in _text(app, "#pending-result")
            assert "1 pending item(s)" in _text(app, "#pending-subtitle")
            assert len(provider.requests) == requests_after_turn
            assert session.tournament.state_version == initial_version + 1
            history = session.service.audit_history()
            entry = history[-1]
            assert entry.source is ChangeSource.ASSISTANT
            assert entry.actor == Actor("assistant", "Dornkirk Assistant")
            assert entry.details_dict()["proposal_id"] == single_id
            assert f"version: {initial_version + 1}" in _text(app, "#context-bar")

            # Next proposal is the reject target; rejection changes nothing.
            preview = _text(app, "#pending-preview")
            assert other.proposal_id in preview
            await _press(pilot, "x")
            assert "Rejected proposal" in _text(app, "#pending-result")
            assert "no state, version, or audit changes" in _text(app, "#pending-result")
            assert "0 pending item(s)" in _text(app, "#pending-subtitle")
            assert session.tournament.state_version == initial_version + 1
            assert len(session.service.audit_history()) == initial_audit_count + 1
            assert pending_ids(app) == []

            # Create a fresh group against the new state, then refresh the pane.
            group = session.proposal_client.create_group(
                [
                    _record_request(division, 2, 410, 380),
                    _record_request(division, 99, 1, 1),
                ],
                context=ASSISTANT_CONTEXT,
            )
            await _press(pilot, "r")
            assert "1 pending item(s)" in _text(app, "#pending-subtitle")
            preview = _text(app, "#pending-preview")
            assert "Pending group" in preview
            assert group.group_id in preview
            assert "Group items (1 accepted)" in preview
            assert "Board 2: 3 Cara vs 4 Dan" in preview
            assert "BoardNotFoundError" in preview
            assert "not_found" in preview
            assert "board_number=99" in preview

            await _press(pilot, "c")
            result_text = _text(app, "#pending-result")
            assert "Group" in result_text
            assert "1 executed" in result_text
            assert "1 planning failure(s)" in result_text
            assert "Per-item results:" in result_text
            assert "BoardNotFoundError" in result_text
            assert "0 pending item(s)" in _text(app, "#pending-subtitle")
            assert "No pending proposals or groups" in _text(app, "#pending-empty")
            assert len(provider.requests) == requests_after_turn
            assert session.tournament.state_version == initial_version + 2
            history = session.service.audit_history()
            last = history[-1]
            assert last.source is ChangeSource.ASSISTANT
            assert last.details_dict()["proposal_id"] == group.items[0].proposal_id
            assert last.details_dict()["group_id"] == group.group_id
            assert f"version: {initial_version + 2}" in _text(app, "#context-bar")
            await _press(pilot, "escape")
            assert isinstance(app.screen, DornkirkRootScreen)
            assert f"version: {initial_version + 2}" in _text(app, "#context-bar")

    asyncio.run(scenario())


def pending_ids(app: DornkirkTuiApp) -> list[str]:
    return [
        review.group_id or review.proposal_id or review.review_id
        for review in app.session.pending_reviews()
    ]


def test_app_pending_review_stale_visible_error_no_writes_and_reject(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            session = app.session
            division = _division(session.tournament)
            session.proposal_client.create_proposal(
                "record_game_result",
                RecordGameResultInput(division.id, 1, 1, 400, 350),
                context=ASSISTANT_CONTEXT,
            )
            with SqliteTournamentRepository.open(path) as repository:
                external = TournamentService(repository)
                external.record_game_result(
                    division.id,
                    1,
                    2,
                    450,
                    300,
                    context=RequestContext(
                        Actor("external-director", "External Director"),
                        ChangeSource.HUMAN,
                    ),
                )
            external_state, external_history = _read_state(path)
            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            preview = _text(app, "#pending-preview")
            assert "State: STALE" in preview
            assert "Stale reason:" in preview
            assert "Prepared against v" in preview
            assert table_rows(app.screen.query_one("#pending-list", DataTable))[0][6] == "STALE"

            await _press(pilot, "c")
            result = _text(app, "#pending-result")
            assert "stale" in result.lower()
            assert "no changes applied" in result.lower()
            assert "1 pending item(s)" in _text(app, "#pending-subtitle")
            assert session.service.get_tournament() == external_state
            assert session.service.audit_history() == external_history
            assert session.header().state_version == external_state.state_version

            await _press(pilot, "x")
            assert "Rejected proposal" in _text(app, "#pending-result")
            assert "0 pending item(s)" in _text(app, "#pending-subtitle")
            assert session.service.get_tournament() == external_state
            assert session.service.audit_history() == external_history
            assert pending_ids(app) == []
            await _press(pilot, "escape")

    asyncio.run(scenario())


def test_help_text_documents_score_entry_and_pending_review(tmp_path: Path) -> None:
    path = tmp_path / "fast.db"
    create_fast_score_fixture(path)

    async def scenario() -> None:
        app = DornkirkTuiApp(startup_path=path)
        async with app.run_test() as pilot:
            await pilot.pause()
            await _press(pilot, "?")
            help_text = static_text(app.screen.query_one("#help-text", Static))
            assert "Score entry (e or s)" in help_text
            assert "Pending proposals/groups (v)" in help_text
            assert "Ctrl+N" in help_text
            assert "No model call" in help_text
            await _press(pilot, "escape")

    asyncio.run(scenario())
