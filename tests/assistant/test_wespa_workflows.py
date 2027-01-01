from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast

from dornkirk.application import (
    InMemoryTournamentRepository,
    ProposalClient,
    TournamentService,
)
from dornkirk.assistant import (
    AssistantSession,
    AssistantTurn,
    FinishReason,
    ScriptedProvider,
    ToolCall,
    ToolKind,
    ToolRuntime,
    default_tool_catalog,
)
from dornkirk.domain import (
    DivisionId,
    PlayerDetails,
    RulesetRef,
    WespaValidationStatus,
)
from dornkirk.wespa import WespaApiError, WespaPlayerRecord
from tests.assistant.helpers import ASSISTANT, HUMAN, tool_arguments
from tests.support import FakePlayerDirectory

RETRIEVED = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _FixedClock:
    def now(self) -> datetime:
        return RETRIEVED


def _record(
    player_id: str = "3039",
    name: str = "Alice Example",
    *,
    country: str = "USA",
    rating: int = 1777,
) -> WespaPlayerRecord:
    return WespaPlayerRecord(
        player_id,
        name,
        country,
        rating,
        f"https://wespa-api.example/v2/player/{player_id}",
    )


def _setup() -> tuple[TournamentService, ProposalClient, DivisionId]:
    service = TournamentService(InMemoryTournamentRepository())
    service.create_tournament(
        name="Assistant Registration",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    return service, ProposalClient(service), tournament.divisions[0].id


def _content(result: Any) -> dict[str, Any]:
    loaded = json.loads(result.model_content())
    assert isinstance(loaded, dict)
    return cast("dict[str, Any]", loaded)


def test_catalog_uses_wespa_workflows_and_hides_untrusted_roster_proposals() -> None:
    catalog = default_tool_catalog()
    names = set(catalog.names())
    assert {"add_player_with_wespa", "verify_player_with_wespa"} <= names
    assert "propose_add_player" not in names
    assert "propose_apply_wespa_player_record" not in names
    assert "propose_start_tournament" not in names
    assert "propose_create_round" not in names
    assert "propose_pair_round" not in names
    assert "propose_record_game_result" not in names
    assert "propose_record_no_show" not in names
    assert "propose_set_draft_round" not in names
    assert "propose_set_draft_board_number" not in names
    assert "propose_set_draft_board_players" not in names
    assert "propose_assign_player_board" not in names
    assert {tool.name for tool in catalog.list_tools(ToolKind.WORKFLOW)} == {
        "add_player_with_wespa",
        "verify_player_with_wespa",
        "start_tournament",
        "create_round",
        "pair_round",
        "record_game_result",
        "record_no_show",
        "set_draft_round",
        "add_draft_board",
        "remove_draft_board",
        "set_draft_board_players",
        "set_draft_board_number",
        "set_draft_board_first_player",
        "add_draft_standalone_outcome",
        "remove_draft_standalone_outcome",
        "assign_player_board",
        "clear_player_board",
        "write_html_artifacts",
    }


def test_add_player_workflow_imports_verified_player_without_pending_proposal() -> None:
    service, client, division_id = _setup()
    directory = FakePlayerDirectory((_record(),))
    runtime = ToolRuntime(
        client,
        ASSISTANT,
        service=service,
        wespa_directory=directory,
        clock=_FixedClock(),
    )

    result = runtime.execute(
        "add_player_with_wespa",
        {"division_id": str(division_id), "name": "alice example", "rating": 1200},
    )
    assert result.ok, result.error
    assert client.list_proposals() == ()
    player = service.get_tournament().divisions[0].players[0]
    assert player.details.name == "Alice Example"
    assert player.details.wespa_id == "3039"
    assert player.details.rating == 1777
    assert player.details.country == "USA"
    assert player.details.wespa_validation.status is WespaValidationStatus.VERIFIED
    assert service.audit_history()[-1].operation == "player.add_verified"
    assert service.audit_history()[-1].source.value == "assistant"
    payload = _content(result)["result"]
    assert payload["verified_count"] == 1
    assert payload["unverified_names"] == []
    assert payload["api_unavailable"] is False


def test_add_player_workflow_ambiguous_and_outage_fall_back_to_unverified_without_pending() -> None:
    service, client, division_id = _setup()
    directory = FakePlayerDirectory(
        (
            _record("1", "Bob Example", rating=1700),
            _record("2", "Bob Example", rating=1600),
        )
    )
    runtime = ToolRuntime(
        client,
        ASSISTANT,
        service=service,
        wespa_directory=directory,
        clock=_FixedClock(),
    )

    ambiguous = runtime.execute(
        "add_player_with_wespa",
        {"division_id": str(division_id), "name": "Bob Example", "rating": 1500},
    )
    assert ambiguous.ok, ambiguous.error
    assert client.list_proposals() == ()
    bob = service.get_tournament().divisions[0].players[0]
    assert bob.details.name == "Bob Example"
    assert bob.details.rating == 1500
    assert bob.details.wespa_validation.status is WespaValidationStatus.UNVERIFIED
    ambiguous_payload = _content(ambiguous)["result"]
    assert ambiguous_payload["verified_count"] == 0
    assert ambiguous_payload["unverified_names"] == ["Bob Example"]
    assert len(ambiguous_payload["players"][0]["candidates"]) == 2

    directory.search_error = WespaApiError("WESPA API request failed: offline", url="https://x")
    outage = runtime.execute(
        "add_player_with_wespa",
        {"division_id": str(division_id), "name": "Cara New"},
    )
    assert outage.ok, outage.error
    assert client.list_proposals() == ()
    cara = service.get_tournament().divisions[0].players[1]
    assert cara.details.wespa_validation.status is WespaValidationStatus.UNVERIFIED
    outage_payload = _content(outage)["result"]
    assert outage_payload["api_unavailable"] is True
    assert outage_payload["unverified_names"] == ["Cara New"]
    assert "offline" in outage_payload["players"][0]["lookup_error"]


def test_verify_player_workflow_updates_existing_player_and_leaves_ambiguity_unchanged() -> None:
    service, client, division_id = _setup()
    tournament = service.add_player(
        division_id,
        PlayerDetails("Alice Example", rating=1700),
        context=HUMAN,
    )
    player_id = tournament.divisions[0].players[0].id
    directory = FakePlayerDirectory((_record(),))
    runtime = ToolRuntime(
        client,
        ASSISTANT,
        service=service,
        wespa_directory=directory,
        clock=_FixedClock(),
    )

    result = runtime.execute(
        "verify_player_with_wespa",
        {"player_id": str(player_id)},
    )
    assert result.ok, result.error
    assert client.list_proposals() == ()
    player = service.get_tournament().divisions[0].players[0]
    assert player.details.wespa_validation.status is WespaValidationStatus.VERIFIED
    assert player.details.wespa_id == "3039"
    assert service.audit_history()[-1].operation == "player.wespa_verify"
    assert _content(result)["result"]["verified"] is True

    no_match_directory = FakePlayerDirectory()
    no_match_runtime = ToolRuntime(
        client,
        ASSISTANT,
        service=service,
        wespa_directory=no_match_directory,
        clock=_FixedClock(),
    )
    before = service.get_tournament()
    unresolved = no_match_runtime.execute(
        "verify_player_with_wespa",
        {"player_id": str(player_id), "wespa_id": "999"},
    )
    assert unresolved.ok, unresolved.error
    assert service.get_tournament() == before
    assert _content(unresolved)["result"]["verified"] is False


def test_scripted_session_adds_player_directly_and_reports_no_pending_work() -> None:
    service, client, division_id = _setup()
    directory = FakePlayerDirectory((_record(),))
    provider = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    ToolCall(
                        "add-alice",
                        "add_player_with_wespa",
                        tool_arguments({"division_id": str(division_id), "name": "Alice Example"}),
                    ),
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Alice was added and verified.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    session = AssistantSession(
        service,
        client,
        provider,
        context=ASSISTANT,
        wespa_directory=directory,
        clock=_FixedClock(),
    )

    result = session.send_message("Add Alice Example to Open.")
    assert result.ok
    assert result.final_text == "Alice was added and verified."
    assert result.pending_proposals == ()
    assert result.pending_groups == ()
    execution = result.tool_executions[0]
    assert execution.kind is ToolKind.WORKFLOW
    assert execution.status == "executed"
    assert execution.ok
    player = service.get_tournament().divisions[0].players[0]
    assert player.details.name == "Alice Example"
    assert player.details.wespa_validation.status is WespaValidationStatus.VERIFIED
    assert client.list_proposals() == ()


def test_start_proposal_is_not_created_while_a_player_is_unverified() -> None:
    service, client, division_id = _setup()
    directory = FakePlayerDirectory()
    runtime = ToolRuntime(
        client,
        ASSISTANT,
        service=service,
        wespa_directory=directory,
        clock=_FixedClock(),
    )
    added = runtime.execute(
        "add_player_with_wespa",
        {"division_id": str(division_id), "name": "Unresolved Player"},
    )
    assert added.ok, added.error

    start = runtime.execute("start_tournament", {})
    assert not start.ok
    assert start.error is not None
    assert "unverified" in str(start.error).lower()
    assert "Unresolved Player" in str(start.error)
    assert client.list_proposals() == ()


def test_workflows_use_unique_partial_match_and_verify_chosen_candidate() -> None:
    service, client, division_id = _setup()
    unique_directory = FakePlayerDirectory((_record("3039", "Alice Example", rating=1777),))
    runtime = ToolRuntime(
        client,
        ASSISTANT,
        service=service,
        wespa_directory=unique_directory,
        clock=_FixedClock(),
    )
    partial = runtime.execute(
        "add_player_with_wespa",
        {"division_id": str(division_id), "name": "Alice"},
    )
    assert partial.ok, partial.error
    alice = service.get_tournament().divisions[0].players[0]
    assert alice.details.name == "Alice Example"
    assert alice.details.wespa_id == "3039"
    assert alice.details.wespa_validation.status is WespaValidationStatus.VERIFIED

    ambiguous_directory = FakePlayerDirectory(
        (
            _record("1", "Bob Example", rating=1800),
            _record("2", "Bobby Tables", rating=1700),
        )
    )
    ambiguous_runtime = ToolRuntime(
        client,
        ASSISTANT,
        service=service,
        wespa_directory=ambiguous_directory,
        clock=_FixedClock(),
    )
    ambiguous = ambiguous_runtime.execute(
        "add_player_with_wespa",
        {"division_id": str(division_id), "name": "Bob"},
    )
    assert ambiguous.ok, ambiguous.error
    bob = next(
        player
        for player in service.get_tournament().divisions[0].players
        if player.details.name == "Bob"
    )
    assert bob.details.wespa_validation.status is WespaValidationStatus.UNVERIFIED
    payload = _content(ambiguous)["result"]
    assert [candidate["player_id"] for candidate in payload["players"][0]["candidates"]] == [
        "1",
        "2",
    ]

    chosen = ambiguous_runtime.execute(
        "verify_player_with_wespa",
        {"player_id": str(bob.id), "wespa_id": "2"},
    )
    assert chosen.ok, chosen.error
    verified = next(
        player for player in service.get_tournament().divisions[0].players if player.id == bob.id
    )
    assert verified.details.name == "Bobby Tables"
    assert verified.details.wespa_id == "2"
    assert verified.details.wespa_validation.status is WespaValidationStatus.VERIFIED
