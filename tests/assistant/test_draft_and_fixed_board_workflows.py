"""Assistant tests for immediate draft edits and fixed player board assignments."""

from __future__ import annotations

from dornkirk.application import ProposalClient
from dornkirk.assistant import (
    AssistantSession,
    AssistantTurn,
    FinishReason,
    ScriptedProvider,
    ToolCall,
    ToolKind,
)
from dornkirk.domain import Board, TournamentStatus
from tests.assistant.helpers import ASSISTANT, HUMAN, populated_service, tool_arguments


def _call(call_id: str, name: str, arguments: object) -> ToolCall:
    return ToolCall(call_id, name, tool_arguments(arguments))


def _pair_call(division_id: object, round_number: int) -> ToolCall:
    return _call(
        f"pair-{round_number}",
        "pair_round",
        {
            "division_id": str(division_id),
            "round_number": round_number,
            "strategy": {"identifier": "round_robin", "version": "1"},
            "options": {"kind": "round_robin"},
        },
    )


def test_randi_assigned_board_four_for_all_seven_rounds_without_approvals() -> None:
    names = (
        "Randi",
        "Player 2",
        "Player 3",
        "Player 4",
        "Player 5",
        "Player 6",
        "Player 7",
        "Player 8",
    )
    service, _repository, _clock, _generator = populated_service(names=names, planned_rounds=8)
    snapshot = service.get_tournament()
    division = snapshot.divisions[0]
    randi = next(player for player in division.players if player.details.name == "Randi")
    provider = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    _call(
                        "assign-randi",
                        "assign_player_board",
                        {"player_id": str(randi.id), "board_number": 4},
                    ),
                    ToolCall("start", "start_tournament", "{}"),
                    *(_pair_call(division.id, number) for number in range(1, 8)),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Assigned Randi to board 4 and paired rounds 1-7.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    proposal_client = ProposalClient(service)
    session = AssistantSession(service, proposal_client, provider, context=ASSISTANT)

    result = session.send_message("Make sure Randi is at board 4 every round and pair rounds 1-7.")

    assert result.ok
    assert result.pending_proposals == ()
    assert result.pending_groups == ()
    assert proposal_client.list_proposals() == ()
    assert proposal_client.list_groups() == ()
    assert all(
        execution.kind is ToolKind.WORKFLOW and execution.status == "executed"
        for execution in result.tool_executions
    )
    tournament = service.get_tournament()
    assert tournament.status is TournamentStatus.IN_PROGRESS
    updated_randi = next(
        player for player in tournament.divisions[0].players if player.details.name == "Randi"
    )
    assert updated_randi.fixed_board_number == 4
    rounds = tournament.divisions[0].rounds
    assert [round_.number for round_ in rounds] == [1, 2, 3, 4, 5, 6, 7]
    for round_ in rounds:
        games = [board for board in round_.boards if updated_randi.id in board.players]
        assert len(games) == 1
        assert games[0].number == 4
    assert service.audit_history()[-1].operation == "round.pair"


def test_draft_board_edits_execute_immediately_without_pending_proposals() -> None:
    service, _repository, _clock, _generator = populated_service(
        names=("Alice", "Bob", "Cara", "Dan")
    )
    division_id = service.get_tournament().divisions[0].id
    service.start_tournament(context=HUMAN)
    service.create_round(division_id, round_number=1, context=HUMAN)
    snapshot = service.get_tournament()
    players = snapshot.divisions[0].players
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (players[0].id, players[1].id), first_player_id=players[0].id),
            Board(2, (players[2].id, players[3].id), first_player_id=players[2].id),
        ),
        context=HUMAN,
    )
    provider = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    _call(
                        "move-board",
                        "set_draft_board_number",
                        {
                            "division_id": str(division_id),
                            "round_number": 1,
                            "board_number": 1,
                            "new_board_number": 5,
                        },
                    ),
                    _call(
                        "first-player",
                        "set_draft_board_first_player",
                        {
                            "division_id": str(division_id),
                            "round_number": 1,
                            "board_number": 2,
                            "first_player_id": str(players[3].id),
                        },
                    ),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Moved the board and changed first player immediately.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    proposal_client = ProposalClient(service)
    session = AssistantSession(service, proposal_client, provider, context=ASSISTANT)

    result = session.send_message("Move board 1 to board 5 and change board 2 first player.")

    assert result.ok
    assert result.pending_proposals == ()
    assert result.pending_groups == ()
    assert proposal_client.list_proposals() == ()
    assert proposal_client.list_groups() == ()
    round_ = service.get_round(division_id, 1)
    assert [board.number for board in round_.boards] == [2, 5]
    board_two = next(board for board in round_.boards if board.number == 2)
    assert board_two.first_player_id == players[3].id
    assistant_entries = [
        entry for entry in service.audit_history() if entry.source.value == "assistant"
    ]
    assert [entry.operation for entry in assistant_entries] == [
        "round.board.set_number",
        "round.board.set_first_player",
    ]


def test_manual_set_draft_round_workflow_executes_immediately() -> None:
    service, _repository, _clock, _generator = populated_service(
        names=("Alice", "Bob", "Cara", "Dan")
    )
    division_id = service.get_tournament().divisions[0].id
    players = service.get_tournament().divisions[0].players
    provider = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    _call("start", "start_tournament", {}),
                    _call(
                        "create",
                        "create_round",
                        {"division_id": str(division_id), "round_number": 1},
                    ),
                    _call(
                        "set-plan",
                        "set_draft_round",
                        {
                            "division_id": str(division_id),
                            "round_number": 1,
                            "boards": [
                                {
                                    "number": 1,
                                    "players": [str(players[0].id), str(players[1].id)],
                                    "first_player_id": str(players[0].id),
                                    "outcome": None,
                                },
                                {
                                    "number": 2,
                                    "players": [str(players[2].id), str(players[3].id)],
                                    "first_player_id": str(players[2].id),
                                    "outcome": None,
                                },
                            ],
                            "standalone_outcomes": [],
                        },
                    ),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Set the draft plan immediately.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    proposal_client = ProposalClient(service)
    session = AssistantSession(service, proposal_client, provider, context=ASSISTANT)
    result = session.send_message("Start, create round 1, and set the board plan.")
    assert result.ok
    assert proposal_client.list_proposals() == ()
    assert proposal_client.list_groups() == ()
    assert len(service.get_round(division_id, 1).boards) == 2
