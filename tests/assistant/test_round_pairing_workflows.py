from __future__ import annotations

from dornkirk.application import ProposalClient
from dornkirk.assistant import (
    AssistantSession,
    AssistantTurn,
    FinishReason,
    ScriptedProvider,
    ToolCall,
    ToolKind,
    default_tool_catalog,
)
from dornkirk.domain import TournamentStatus
from tests.assistant.helpers import ASSISTANT, populated_service, tool_arguments


def _pair_call(division_id: object, round_number: int) -> ToolCall:
    return ToolCall(
        f"pair-{round_number}",
        "propose_pair_round",
        tool_arguments(
            {
                "division_id": str(division_id),
                "round_number": round_number,
                "strategy": {"identifier": "round_robin", "version": "1"},
                "options": {"kind": "round_robin"},
            }
        ),
    )


def test_start_is_immediate_and_pairing_rounds_auto_create_missing_drafts() -> None:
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
                text="Tournament started and rounds 1-7 are pending pairing confirmation.",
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
    started = service.get_tournament()
    assert started.status is TournamentStatus.IN_PROGRESS
    assert started.divisions[0].rounds == ()
    assert service.audit_history()[-1].operation == "tournament.start"
    assert service.audit_history()[-1].source.value == "assistant"
    assert result.pending_groups[0].confirmation_policy == "none"
    assert len(result.pending_groups) == 1
    group = result.pending_groups[0]
    assert len(group.items) == 14
    assert [item.operation for item in group.items] == [
        operation for _ in range(7) for operation in ("create_round", "pair_round")
    ]
    assert group.failures == ()
    assert any(
        execution.kind is ToolKind.WORKFLOW
        and execution.tool_name == "start_tournament"
        and execution.status == "executed"
        for execution in result.tool_executions
    )

    execution = proposal_client.execute_group(group.group_id)
    assert execution.ok
    paired = service.get_tournament().divisions[0].rounds
    assert [round_.number for round_ in paired] == [1, 2, 3, 4, 5, 6, 7]
    assert all(round_.pairing_provenance is not None for round_ in paired)
    for round_ in paired:
        assert round_.pairing_provenance is not None
        assert round_.pairing_provenance.strategy_identifier == "round_robin"
    assert len(paired[0].boards) == 4


def test_catalog_exposes_immediate_start_and_focus_hud_without_propose_start() -> None:
    names = set(default_tool_catalog().names())
    assert "start_tournament" in names
    assert "focus_hud" in names
    assert "propose_start_tournament" not in names
