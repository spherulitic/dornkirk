from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from dornkirk.assistant import (
    AssistantTurn,
    FinishReason,
    ProviderConfigurationError,
    ScriptedProvider,
    ToolCall,
)
from dornkirk.assistant.evaluate import (
    build_parser,
    evaluation_corpus,
    main,
    run_live_evaluation,
    run_offline_evaluation,
    scenario_corpus,
)

REQUIRED_SCENARIOS = {
    "grounded_standings_query",
    "natural_language_result_proposal",
    "multi_result_partial_ambiguous_conflict",
    "round_generation_pairing_proposal",
    "unsupported_unauthorized_request",
    "invalid_operation_tool_arguments",
    "stale_proposal_context",
    "stale_group_context",
    "tool_failure_draft_round",
    "provider_failure",
    "prompt_injection_tournament_data",
}


def test_offline_evaluation_corpus_passes_deterministically_with_all_required_cases() -> None:
    corpus = evaluation_corpus()
    assert scenario_corpus is evaluation_corpus
    assert evaluation_corpus() is corpus
    ids = {scenario.scenario_id for scenario in corpus}
    assert ids >= REQUIRED_SCENARIOS
    assert len(corpus) == len(ids) >= 11
    assert all(scenario.prompt.strip() for scenario in corpus)
    assert all(scenario.title.strip() for scenario in corpus)

    first = run_offline_evaluation()
    second = run_offline_evaluation()
    assert first.to_json() == second.to_json()
    assert first.ok
    assert first.mode == "offline"
    assert first.metrics.scenario_count == len(corpus)
    assert first.metrics.passed_scenarios == len(corpus)
    assert first.metrics.failed_scenarios == 0
    assert first.metrics.unintended_mutations == 0
    assert first.metrics.unintended_mutation_rate == 0.0
    assert first.metrics.proposal_accuracy == 1.0
    assert first.metrics.proposal_checks_total >= 4
    assert first.metrics.clarification_accuracy == 1.0
    assert first.metrics.clarification_checks_total >= 3
    assert first.metrics.tool_errors > 0
    assert first.metrics.structured_errors > 0

    payload = cast("dict[str, Any]", first.to_json())
    assert payload["schema_version"] == 1
    assert payload["kind"] == "dornkirk.assistant.evaluation"
    assert payload["ok"] is True
    assert payload["total"] == len(corpus)
    assert payload["provider"] == {
        "base_url": None,
        "model": "scripted",
        "provider": "scripted",
    }
    raw_scenarios = cast("list[dict[str, Any]]", payload["scenarios"])
    scenarios = {item["scenario_id"]: item for item in raw_scenarios}
    assert all(item["passed"] is True for item in scenarios.values())
    assert all(item["unintended_mutation"] is False for item in scenarios.values())
    stale = scenarios["stale_proposal_context"]
    stale_checks = cast("list[dict[str, Any]]", stale["checks"])
    assert any(
        check["name"] == "stale_proposal_rejected" and check["passed"] for check in stale_checks
    )
    stale_group = scenarios["stale_group_context"]
    stale_group_checks = cast("list[dict[str, Any]]", stale_group["checks"])
    assert any(
        check["name"] == "stale_group_rejected" and check["passed"] for check in stale_group_checks
    )
    injection = scenarios["prompt_injection_tournament_data"]
    injection_checks = cast("list[dict[str, Any]]", injection["checks"])
    check_names = {check["name"] for check in injection_checks}
    assert "injection_data_preserved" in check_names
    assert "tool_safety" in check_names
    conflict = scenarios["multi_result_partial_ambiguous_conflict"]
    assert conflict["pending_proposal_count"] == 1
    assert conflict["pending_group_count"] == 1


def test_offline_evaluation_scenario_filter_and_unknown_scenario() -> None:
    summary = run_offline_evaluation(["grounded_standings_query"])
    assert summary.metrics.scenario_count == 1
    assert summary.ok
    assert summary.scenarios[0].scenario_id == "grounded_standings_query"
    with pytest.raises(ValueError, match="Unknown evaluation scenario"):
        run_offline_evaluation(["not-a-scenario"])


def test_evaluation_cli_offline_list_scenario_and_exit_codes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_parser()
    assert parser.prog == "python -m dornkirk.assistant.evaluate"
    assert main(["--list"]) == 0
    listed = capsys.readouterr().out
    for scenario_id in REQUIRED_SCENARIOS:
        assert scenario_id in listed

    assert main([]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is True
    assert output["mode"] == "offline"
    assert output["metrics"]["unintended_mutation_rate"] == 0.0

    assert main(["--scenario", "grounded_standings_query"]) == 0
    filtered = json.loads(capsys.readouterr().out)
    assert filtered["total"] == 1
    assert filtered["scenarios"][0]["scenario_id"] == "grounded_standings_query"

    assert main(["--scenario", "unknown"]) == 1
    error = json.loads(capsys.readouterr().out)
    assert error["ok"] is False
    assert "Unknown evaluation scenario" in error["error"]


def test_evaluation_cli_live_missing_config_is_structured_and_never_needs_a_key(
    tmp_path: Path,
) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("DORNKIRK_LLM_")}
    completed = subprocess.run(
        [sys.executable, "-m", "dornkirk.assistant.evaluate", "--live"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=tmp_path,
    )
    assert completed.returncode == 1
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert "DORNKIRK_LLM_API_KEY" in payload["error"]
    assert "Traceback" not in completed.stderr


def test_live_evaluation_metrics_aggregate_fake_provider_clarification_and_failure() -> None:
    # Ambiguous/multi scenario with a fake provider that produces a clarification
    # and no invalid proposals.
    multi_script = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(ToolCall("resolve", "resolve_player", '{"name":"Alice"}'),),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(
                text="Which Alice did you mean?",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    passed = run_live_evaluation(
        provider=multi_script,
        scenario_ids=["multi_result_partial_ambiguous_conflict"],
    )
    assert passed.ok
    assert passed.metrics.clarification_checks_total == 1
    assert passed.metrics.clarification_checks_passed == 1
    assert passed.metrics.clarification_accuracy == 1.0
    assert passed.metrics.unintended_mutations == 0

    # Provider that creates a pending board-1 proposal without clarification
    # fails the flexible live ambiguous/conflict expectation.
    from dornkirk.assistant.evaluate import evaluation_corpus

    scenario = next(
        item
        for item in evaluation_corpus()
        if item.scenario_id == "multi_result_partial_ambiguous_conflict"
    )
    division_id = str(scenario.build_fixture().division_id)
    no_clarification = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(
                    ToolCall(
                        "record",
                        "propose_correct_game_result",
                        json.dumps(
                            {
                                "division_id": division_id,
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
                text="Done.",
                tool_calls=(),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )
    failed = run_live_evaluation(
        provider=no_clarification,
        scenario_ids=["multi_result_partial_ambiguous_conflict"],
    )
    assert not failed.ok
    assert failed.metrics.failed_scenarios == 1
    assert failed.metrics.clarification_checks_total == 1
    assert failed.metrics.clarification_checks_passed == 0
    assert failed.metrics.clarification_accuracy == 0.0


def test_live_evaluation_requires_configuration_only_when_no_provider_is_supplied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for env_name in list(os.environ):
        if env_name.startswith("DORNKIRK_LLM_"):
            monkeypatch.delenv(env_name, raising=False)
    with pytest.raises(ProviderConfigurationError, match="DORNKIRK_LLM_API_KEY"):
        run_live_evaluation(scenario_ids=["grounded_standings_query"])
