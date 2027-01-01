from __future__ import annotations

from dornkirk.application import ProposalClient, TournamentService
from dornkirk.assistant import (
    AssistantSession,
    AssistantTurn,
    FinishReason,
    ScriptedProvider,
    ToolCall,
    ToolKind,
    default_tool_catalog,
)
from dornkirk.domain import Board, TournamentStatus
from tests.assistant.helpers import ASSISTANT, HUMAN, populated_service, tool_arguments


def _pair_call(division_id: object, round_number: int) -> ToolCall:
    return ToolCall(
        f"pair-{round_number}",
        "pair_round",
        tool_arguments(
            {
                "division_id": str(division_id),
                "round_number": round_number,
                "strategy": {"identifier": "round_robin", "version": "1"},
                "options": {"kind": "round_robin"},
            }
        ),
    )


def test_start_and_pairing_rounds_are_immediate_and_auto_create_missing_drafts() -> None:
    service, _repository, _clock, _generator = populated_service(
        names=tuple(f"Player {index}" for index in range(1, 9)),
        planned_rounds=8,
    )
    snapshot = service.get_tournament()
    division_id = snapshot.divisions[0].id
    provider = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    ToolCall("start", "start_tournament", "{}"),
                    *(_pair_call(division_id, number) for number in range(1, 8)),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Tournament started; rounds 1-7 are paired as round robin.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    proposal_client = ProposalClient(service)
    session = AssistantSession(
        service,
        proposal_client,
        provider,
        context=ASSISTANT,
    )

    result = session.send_message("Start the tournament and pair the first 7 rounds as RR.")

    assert result.ok
    assert result.pending_proposals == ()
    assert result.pending_groups == ()
    assert result.tool_call_count == 8
    assert proposal_client.list_proposals() == ()
    assert proposal_client.list_groups() == ()
    paired_tournament = service.get_tournament()
    assert paired_tournament.status is TournamentStatus.IN_PROGRESS
    assert all(
        execution.kind is ToolKind.WORKFLOW and execution.status == "executed"
        for execution in result.tool_executions
    )
    paired = paired_tournament.divisions[0].rounds
    assert [round_.number for round_ in paired] == [1, 2, 3, 4, 5, 6, 7]
    for round_ in paired:
        assert round_.pairing_provenance is not None
        assert round_.pairing_provenance.strategy_identifier == "round_robin"
    assert len(paired[0].boards) == 4
    assistant_entries = [
        entry for entry in service.audit_history() if entry.source.value == "assistant"
    ]
    assert [entry.operation for entry in assistant_entries] == [
        "tournament.start",
        *(operation for _ in range(7) for operation in ("round.create", "round.pair")),
    ]


def _started_round(service: TournamentService) -> tuple[object, object]:
    tournament = service.get_tournament()
    division = tournament.divisions[0]
    players = division.players
    service.start_tournament(context=HUMAN)
    service.create_round(division.id, round_number=1, context=HUMAN)
    service.set_draft_round(
        division.id,
        1,
        (
            Board(1, (players[0].id, players[1].id)),
            Board(2, (players[2].id, players[3].id)),
        ),
        context=HUMAN,
    )
    service.start_round(division.id, 1, context=HUMAN)
    return division.id, players


def test_new_result_is_immediate_while_correction_remains_pending_approval() -> None:
    service, _repository, _clock, _generator = populated_service(
        names=("Alice", "Bob", "Cara", "Dan")
    )
    division_id, players = _started_round(service)
    proposal_client = ProposalClient(service)
    provider = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    ToolCall(
                        "record-board-1",
                        "record_game_result",
                        tool_arguments(
                            {
                                "division_id": str(division_id),
                                "round_number": 1,
                                "board_number": 1,
                                "score_1": 400,
                                "score_2": 350,
                            }
                        ),
                    ),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Recorded board 1 as 400-350.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
            AssistantTurn(
                text=None,
                tool_calls=(
                    ToolCall(
                        "correct-board-1",
                        "propose_correct_game_result",
                        tool_arguments(
                            {
                                "division_id": str(division_id),
                                "round_number": 1,
                                "board_number": 1,
                                "score_1": 420,
                                "score_2": 350,
                            }
                        ),
                    ),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Approval needed to correct board 1 to 420-350. Reply approve or reject.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    session = AssistantSession(
        service,
        proposal_client,
        provider,
        context=ASSISTANT,
    )

    recorded = session.send_message("Record board 1 as 400-350.")

    assert recorded.ok
    assert recorded.pending_proposals == ()
    assert recorded.pending_groups == ()
    assert service.audit_history()[-1].operation == "result.game.record"
    assert service.audit_history()[-1].source.value == "assistant"
    assert service.get_tournament().divisions[0].rounds[0].boards[0].outcome is not None
    assert proposal_client.list_proposals() == ()

    corrected = session.send_message("Change board 1 to 420-350.")

    assert corrected.ok
    assert len(corrected.pending_proposals) == 1
    assert corrected.pending_groups == ()
    pending = corrected.pending_proposals[0]
    assert pending.operation == "correct_game_result"
    assert pending.confirmation_policy == "confirm"
    assert len(proposal_client.list_proposals()) == 1
    assert players


def test_catalog_exposes_immediate_workflows_without_propose_result_or_pairing() -> None:
    names = set(default_tool_catalog().names())
    for immediate in (
        "start_tournament",
        "create_round",
        "pair_round",
        "record_game_result",
        "record_no_show",
        "focus_hud",
    ):
        assert immediate in names
    for hidden in (
        "propose_start_tournament",
        "propose_create_round",
        "propose_pair_round",
        "propose_record_game_result",
        "propose_record_no_show",
    ):
        assert hidden not in names
