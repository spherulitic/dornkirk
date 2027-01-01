"""Assistant tests for immediate split HTML artifact output."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from dornkirk.application import ProposalClient
from dornkirk.application.reporting import HtmlReportWriter
from dornkirk.assistant import (
    ASSISTANT_SYSTEM_INSTRUCTIONS,
    AssistantSession,
    AssistantTurn,
    FinishReason,
    ScriptedProvider,
    ToolCall,
    ToolKind,
    ToolRuntime,
)
from tests.assistant.helpers import (
    ASSISTANT,
    HUMAN,
    make_client,
    populated_service,
)


def _write_tool_turn() -> AssistantTurn:
    return AssistantTurn(
        text=None,
        tool_calls=(ToolCall("write-reports", "write_html_artifacts", "{}"),),
        finish_reason=FinishReason.TOOL_CALLS,
    )


def _final(text: str) -> AssistantTurn:
    return AssistantTurn(text=text, tool_calls=(), finish_reason=FinishReason.STOP)


def test_write_html_artifacts_writes_split_reports_and_overwrites_immediately(
    tmp_path: Path,
) -> None:
    service, _repository, _clock, _generator = populated_service(planned_rounds=2)
    service.start_tournament(context=HUMAN)
    division_id = service.get_tournament().divisions[0].id
    service.create_round(division_id, round_number=1, context=HUMAN)
    before = service.get_tournament()
    history_before = service.audit_history()
    reports = tmp_path / "reports"
    provider = ScriptedProvider(
        [
            _write_tool_turn(),
            _final("Wrote the HTML reports."),
            _write_tool_turn(),
            _final("Updated the HTML reports."),
        ]
    )
    proposal_client = ProposalClient(service)
    session = AssistantSession(
        service,
        proposal_client,
        provider,
        context=ASSISTANT,
        artifact_writer=HtmlReportWriter(reports),
    )
    assert "write_html_artifacts" in ASSISTANT_SYSTEM_INSTRUCTIONS

    first = session.send_message("Write the HTML reports.")
    assert first.ok
    assert first.pending_proposals == ()
    assert first.pending_groups == ()
    assert len(first.tool_executions) == 1
    execution = first.tool_executions[0]
    assert execution.kind is ToolKind.WORKFLOW
    assert execution.ok
    assert execution.status == "executed"
    assert execution.tool_name == "write_html_artifacts"
    assert (reports / "index.html").is_file()
    assert (reports / "pairings-open-01.html").is_file()
    assert (reports / "standings-open.html").is_file()
    assert (reports / "scorecard-open-alice.html").is_file()
    assert (reports / "scorecard-open-bob.html").is_file()
    index_text = (reports / "index.html").read_text(encoding="utf-8")
    assert "pairings-open-01.html" in index_text
    assert "scorecard-open-alice.html" in index_text
    assert service.get_tournament() == before
    assert service.audit_history() == history_before

    unrelated = reports / "keep.html"
    unrelated.write_text("keep", encoding="utf-8")
    (reports / "pairings-open-01.html").write_text("stale", encoding="utf-8")
    second = session.send_message("Update the HTML reports.")
    assert second.ok
    assert cast(dict[str, Any], second.tool_executions[0].full_payload["result"])[
        "overwritten"
    ] == [
        str(reports / "index.html"),
        str(reports / "pairings-open-01.html"),
        str(reports / "standings-open.html"),
        str(reports / "scorecard-open-alice.html"),
        str(reports / "scorecard-open-bob.html"),
        str(reports / "scorecard-open-cara.html"),
        str(reports / "scorecard-open-dan.html"),
    ]
    assert "Round 1" in (reports / "pairings-open-01.html").read_text(encoding="utf-8")
    assert unrelated.read_text(encoding="utf-8") == "keep"
    assert service.get_tournament() == before
    assert service.audit_history() == history_before


def test_write_html_artifacts_tool_errors_when_unconfigured_or_unwritable(
    tmp_path: Path,
) -> None:
    service, _repository, _clock, _generator = populated_service()
    client, _ids = make_client(service)
    runtime = ToolRuntime(client, ASSISTANT, service=service)

    unconfigured = runtime.execute("write_html_artifacts", "{}")
    assert unconfigured.ok is False
    error = cast("dict[str, Any]", json.loads(unconfigured.model_content())["error"])
    assert "not configured" in error["message"]

    not_a_directory = tmp_path / "file.html"
    not_a_directory.write_text("x", encoding="utf-8")
    configured = ToolRuntime(
        client,
        ASSISTANT,
        service=service,
        artifact_writer=HtmlReportWriter(not_a_directory),
    )
    failed = configured.execute("write_html_artifacts", "{}")
    assert failed.ok is False
    error = cast("dict[str, Any]", json.loads(failed.model_content())["error"])
    assert "not a directory" in error["message"]
