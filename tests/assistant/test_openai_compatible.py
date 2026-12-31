from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any, cast

import pytest

from dornkirk.assistant import (
    AssistantMessage,
    AssistantSession,
    AssistantTurn,
    CompletionRequest,
    FinishReason,
    HttpRequest,
    HttpResponse,
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderTimeoutError,
    SystemMessage,
    ToolCall,
    ToolDefinition,
    ToolKind,
    ToolResultMessage,
    Usage,
    UserMessage,
    build_openai_request_payload,
    load_config_from_env,
    load_openai_compatible_config,
    map_openai_response,
    redact_secrets,
)
from dornkirk.assistant.evaluate import run_live_evaluation
from tests.assistant.helpers import ASSISTANT, make_client, populated_service

SECRET = "sk-test-secret-value-123456"


class MockTransport:
    def __init__(
        self,
        responses: list[HttpResponse | Exception | Callable[[HttpRequest], HttpResponse]],
    ) -> None:
        self._responses = list(responses)
        self.requests: list[HttpRequest] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("mock transport has no remaining responses")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return response(request)
        return response


def _json_response(payload: object, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload).encode("utf-8"),
    )


def _success_payload(
    *,
    content: str | None = "hello",
    tool_calls: list[dict[str, object]] | None = None,
    finish_reason: str | None = "stop",
    usage: dict[str, object] | None = None,
) -> dict[str, object]:
    message: dict[str, object] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    payload: dict[str, object] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def _config(**overrides: object) -> OpenAICompatibleConfig:
    defaults: dict[str, object] = {
        "base_url": "https://api.example.test/v1",
        "model": "deepseek-chat",
        "api_key": SECRET,
        "timeout_seconds": 5.0,
        "max_retries": 2,
        "retry_backoff_seconds": 0.25,
        "max_retry_backoff_seconds": 1.0,
    }
    defaults.update(overrides)
    return OpenAICompatibleConfig(**defaults)  # type: ignore[arg-type]


def test_config_validation_env_loading_and_credential_free_metadata() -> None:
    config = _config()
    assert config.endpoint_url == "https://api.example.test/v1/chat/completions"
    assert SECRET not in repr(config)
    assert SECRET not in str(config)
    metadata = config.public_metadata()
    assert metadata["model"] == "deepseek-chat"
    assert metadata["provider"] == "openai_compatible"
    assert SECRET not in json.dumps(metadata)
    sensitive_url_config = _config(
        base_url="https://user:url-secret@api.example.test/v1?key=leaked"
    )
    sensitive_metadata = sensitive_url_config.public_metadata()
    assert "url-secret" not in sensitive_metadata["base_url"]
    assert "key=leaked" not in sensitive_metadata["base_url"]
    assert "url-secret" not in sensitive_metadata["endpoint_url"]

    explicit = _config(chat_completions_url="https://gateway.example.test/custom/chat/completions")
    assert explicit.endpoint_url == "https://gateway.example.test/custom/chat/completions"

    env = {
        "DORNKIRK_LLM_BASE_URL": "https://api.deepseek.com",
        "DORNKIRK_LLM_MODEL": "deepseek-chat",
        "DORNKIRK_LLM_API_KEY": SECRET,
        "DORNKIRK_LLM_TIMEOUT_SECONDS": "12.5",
        "DORNKIRK_LLM_MAX_RETRIES": "1",
        "DORNKIRK_LLM_RETRY_BACKOFF_SECONDS": "0.1",
        "DORNKIRK_LLM_MAX_RETRY_BACKOFF_SECONDS": "2",
    }
    loaded = load_openai_compatible_config(env)
    assert loaded.base_url == "https://api.deepseek.com"
    assert loaded.model == "deepseek-chat"
    assert loaded.api_key == SECRET
    assert loaded.timeout_seconds == 12.5
    assert loaded.max_retries == 1
    assert loaded.retry_backoff_seconds == 0.1
    assert loaded.max_retry_backoff_seconds == 2.0
    assert load_config_from_env is load_openai_compatible_config

    with pytest.raises(ProviderConfigurationError) as missing:
        load_openai_compatible_config({"DORNKIRK_LLM_BASE_URL": "https://api.example.test"})
    message = str(missing.value)
    assert "DORNKIRK_LLM_MODEL" in message
    assert "DORNKIRK_LLM_API_KEY" in message
    assert missing.value.kind == "configuration"
    with pytest.raises(ProviderConfigurationError, match="DORNKIRK_LLM_API_KEY"):
        load_openai_compatible_config(
            {
                "DORNKIRK_LLM_BASE_URL": "https://api.example.test",
                "DORNKIRK_LLM_MODEL": "m",
            }
        )
    with pytest.raises(ProviderConfigurationError, match="must be a number"):
        load_openai_compatible_config({**env, "DORNKIRK_LLM_TIMEOUT_SECONDS": "nope"})

    with pytest.raises(ProviderConfigurationError, match="API key"):
        _config(api_key="  ")
    with pytest.raises(ProviderConfigurationError, match="model"):
        _config(model="")
    with pytest.raises(ProviderConfigurationError, match="base URL"):
        _config(base_url="")
    with pytest.raises(ProviderConfigurationError, match="timeout"):
        _config(timeout_seconds=0)
    with pytest.raises(ProviderConfigurationError, match="max_retries"):
        _config(max_retries=-1)
    with pytest.raises(ProviderConfigurationError, match="max_retry_backoff"):
        _config(retry_backoff_seconds=2.0, max_retry_backoff_seconds=1.0)
    zero_backoff = _config(retry_backoff_seconds=0.0, max_retry_backoff_seconds=0.0)
    assert zero_backoff.retry_backoff_seconds == 0.0
    assert zero_backoff.max_retry_backoff_seconds == 0.0
    with pytest.raises(ProviderConfigurationError, match="invalid port"):
        _config(base_url="https://api.example.test:99999/v1")
    with pytest.raises(ProviderConfigurationError, match="http"):
        _config(base_url="ftp://api.example.test/v1")


def test_request_mapping_messages_tools_and_response_mapping() -> None:
    definition = ToolDefinition(
        name="query_get_tournament",
        description="Read state",
        input_schema={"type": "object", "properties": {}},
        kind=ToolKind.QUERY,
        operation="get_tournament",
    )
    call = ToolCall("call-1", "query_get_tournament", "{}")
    request = CompletionRequest(
        messages=(
            SystemMessage("be safe"),
            UserMessage("show state"),
            AssistantMessage("checking", (call,)),
            ToolResultMessage("call-1", "query_get_tournament", '{"ok":true}'),
        ),
        tools=(definition,),
    )
    payload = build_openai_request_payload(request, model="override-model")
    assert payload["model"] == "override-model"
    assert payload["stream"] is False
    messages = cast("list[dict[str, object]]", payload["messages"])
    assert messages == [
        {"role": "system", "content": "be safe"},
        {"role": "user", "content": "show state"},
        {
            "role": "assistant",
            "content": "checking",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "query_get_tournament", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": '{"ok":true}'},
    ]
    tools = cast("list[dict[str, object]]", payload["tools"])
    assert tools == [
        {
            "type": "function",
            "function": {
                "name": "query_get_tournament",
                "description": "Read state",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    # Assistant text None maps to empty string content, tool_calls still included.
    assistant_only = build_openai_request_payload(
        CompletionRequest(messages=(AssistantMessage(None, (call,)),)),
        model="m",
    )
    assistant_message = cast("list[dict[str, object]]", assistant_only["messages"])[0]
    assert assistant_message["content"] == ""
    assert "tools" not in assistant_only

    transport = MockTransport(
        [
            _json_response(
                _success_payload(
                    content=None,
                    finish_reason="tool_calls",
                    usage={
                        "prompt_tokens": 10,
                        "completion_tokens": 4,
                        "total_tokens": 14,
                    },
                    tool_calls=[
                        {
                            "id": "call-a",
                            "type": "function",
                            "function": {
                                "name": "query_get_tournament",
                                "arguments": "{}",
                            },
                        },
                        {
                            "id": "call-b",
                            "type": "function",
                            "function": {
                                "name": "resolve_player",
                                "arguments": '{"name":"Alice"}',
                            },
                        },
                    ],
                )
            )
        ]
    )
    provider = OpenAICompatibleProvider(_config(), transport=transport, sleep=lambda _: None)
    turn = provider.complete(request)
    assert turn.text is None
    assert turn.finish_reason is FinishReason.TOOL_CALLS
    assert turn.usage == Usage(input_tokens=10, output_tokens=4, total_tokens=14)
    assert turn.tool_calls == (
        ToolCall("call-a", "query_get_tournament", "{}"),
        ToolCall("call-b", "resolve_player", '{"name":"Alice"}'),
    )
    sent = transport.requests[0]
    assert sent.method == "POST"
    assert sent.url == "https://api.example.test/v1/chat/completions"
    assert sent.headers["Authorization"] == f"Bearer {SECRET}"
    assert sent.headers["Content-Type"] == "application/json"
    assert sent.timeout_seconds == 5.0
    assert SECRET not in repr(sent)
    sent_payload = json.loads(sent.body.decode("utf-8"))
    assert sent_payload["model"] == "deepseek-chat"
    assert provider.public_metadata()["model"] == "deepseek-chat"
    assert SECRET not in repr(provider)
    assert provider.config.model == "deepseek-chat"

    mapped = map_openai_response(
        _success_payload(
            content="final",
            finish_reason="stop",
            usage={"prompt_tokens": 1, "completion_tokens": None, "total_tokens": 1},
        )
    )
    assert mapped.text == "final"
    assert mapped.finish_reason is FinishReason.STOP
    assert mapped.usage == Usage(input_tokens=1, output_tokens=None, total_tokens=1)
    for raw, expected in (
        ("stop", FinishReason.STOP),
        ("tool_calls", FinishReason.TOOL_CALLS),
        ("function_call", FinishReason.TOOL_CALLS),
        ("length", FinishReason.LENGTH),
        ("error", FinishReason.ERROR),
        ("content_filter", FinishReason.ERROR),
    ):
        assert map_openai_response(_success_payload(finish_reason=raw)).finish_reason is expected
    assert (
        map_openai_response(_success_payload(finish_reason=None)).finish_reason is FinishReason.STOP
    )
    assert (
        map_openai_response(
            _success_payload(
                content=None,
                finish_reason=None,
                tool_calls=[
                    {
                        "id": "c",
                        "function": {"name": "n", "arguments": "{}"},
                    }
                ],
            )
        ).finish_reason
        is FinishReason.TOOL_CALLS
    )


def test_malformed_response_shapes_invalid_json_and_arguments_are_typed_errors() -> None:
    with pytest.raises(ProviderResponseError) as bad_shape:
        map_openai_response({"choices": []})
    assert bad_shape.value.kind == "invalid_response"
    with pytest.raises(ProviderResponseError):
        map_openai_response({"choices": [{"message": {"content": 123}, "finish_reason": "stop"}]})
    with pytest.raises(ProviderResponseError):
        map_openai_response(
            {
                "choices": [
                    {
                        "message": {"content": None, "tool_calls": "nope"},
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        )
    with pytest.raises(ProviderResponseError) as missing_id:
        map_openai_response(
            _success_payload(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[{"type": "function", "function": {"name": "x", "arguments": "{}"}}],
            )
        )
    assert missing_id.value.kind == "malformed_tool_call"
    with pytest.raises(ProviderResponseError) as missing_name:
        map_openai_response(
            _success_payload(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[{"id": "c", "function": {"arguments": "{}"}}],
            )
        )
    assert missing_name.value.kind == "malformed_tool_call"
    with pytest.raises(ProviderResponseError) as bad_args_shape:
        map_openai_response(
            _success_payload(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[{"id": "c", "function": {"name": "x", "arguments": {"not": "string"}}}],
            )
        )
    assert bad_args_shape.value.kind == "malformed_tool_call"
    with pytest.raises(ProviderResponseError) as malformed_args:
        map_openai_response(
            _success_payload(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[{"id": "c", "function": {"name": "x", "arguments": "{not-json"}}],
            )
        )
    assert malformed_args.value.kind == "malformed_tool_arguments"
    with pytest.raises(ProviderResponseError) as array_args:
        map_openai_response(
            _success_payload(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[{"id": "c", "function": {"name": "x", "arguments": "[1,2]"}}],
            )
        )
    assert array_args.value.kind == "malformed_tool_arguments"
    with pytest.raises(ProviderResponseError):
        map_openai_response(_success_payload(finish_reason="weird"))
    with pytest.raises(ProviderResponseError):
        map_openai_response(
            _success_payload(usage={"prompt_tokens": -1, "completion_tokens": 1, "total_tokens": 0})
        )
    with pytest.raises(ProviderResponseError):
        map_openai_response(
            _success_payload(
                usage={"prompt_tokens": True, "completion_tokens": 1, "total_tokens": 0}
            )
        )

    invalid_json_transport = MockTransport(
        [HttpResponse(status=200, headers={}, body=b"{not json")]
    )
    provider = OpenAICompatibleProvider(
        _config(max_retries=2), transport=invalid_json_transport, sleep=lambda _: None
    )
    with pytest.raises(ProviderResponseError) as invalid_json:
        provider.complete(CompletionRequest(messages=(UserMessage("hi"),)))
    assert invalid_json.value.kind == "invalid_json"
    assert len(invalid_json_transport.requests) == 1


def test_http_error_retry_policy_timeouts_and_connection_errors() -> None:
    sleeps: list[float] = []
    transport = MockTransport(
        [
            HttpResponse(status=429, headers={}, body=b'{"error":"slow down"}'),
            HttpResponse(status=503, headers={}, body=b"unavailable"),
            _json_response(_success_payload(content="recovered")),
        ]
    )
    provider = OpenAICompatibleProvider(_config(), transport=transport, sleep=sleeps.append)
    turn = provider.complete(CompletionRequest(messages=(UserMessage("hi"),)))
    assert turn.text == "recovered"
    assert len(transport.requests) == 3
    assert sleeps == [0.25, 0.5]

    # 401/400 auth/validation errors are not retried and preserve status metadata.
    for status in (400, 401, 403, 422):
        auth_transport = MockTransport([HttpResponse(status=status, headers={}, body=b"bad")])
        auth_sleeps: list[float] = []
        auth_provider = OpenAICompatibleProvider(
            _config(max_retries=3), transport=auth_transport, sleep=auth_sleeps.append
        )
        with pytest.raises(ProviderHTTPError) as error:
            auth_provider.complete(CompletionRequest(messages=(UserMessage("hi"),)))
        assert error.value.status_code == status
        assert error.value.retryable is False
        assert error.value.kind == "http_error"
        assert len(auth_transport.requests) == 1
        assert auth_sleeps == []

    # Exhausted transient HTTP retries raise a typed retryable error after bounded attempts.
    exhausted_transport = MockTransport(
        [HttpResponse(status=500, headers={}, body=b"boom") for _ in range(3)]
    )
    exhausted_sleeps: list[float] = []
    exhausted = OpenAICompatibleProvider(
        _config(max_retries=2), transport=exhausted_transport, sleep=exhausted_sleeps.append
    )
    with pytest.raises(ProviderHTTPError) as exhausted_error:
        exhausted.complete(CompletionRequest(messages=(UserMessage("hi"),)))
    assert exhausted_error.value.status_code == 500
    assert exhausted_error.value.retryable is True
    assert len(exhausted_transport.requests) == 3
    assert exhausted_sleeps == [0.25, 0.5]

    # Timeout and connection failures retry and preserve bounded metadata.
    timeout_transport = MockTransport(
        [
            TimeoutError("timed out"),
            ProviderConnectionError("temporary connection error"),
            _json_response(_success_payload(content="ok")),
        ]
    )
    timeout_sleeps: list[float] = []
    timeout_provider = OpenAICompatibleProvider(
        _config(max_retries=2), transport=timeout_transport, sleep=timeout_sleeps.append
    )
    assert timeout_provider.complete(CompletionRequest(messages=(UserMessage("hi"),))).text == "ok"
    assert timeout_sleeps == [0.25, 0.5]

    timeout_exhausted = OpenAICompatibleProvider(
        _config(max_retries=1),
        transport=MockTransport([TimeoutError("t"), TimeoutError("t")]),
        sleep=lambda _: None,
    )
    with pytest.raises(ProviderTimeoutError) as timeout_error:
        timeout_exhausted.complete(CompletionRequest(messages=(UserMessage("hi"),)))
    assert timeout_error.value.retryable is True
    assert timeout_error.value.kind == "timeout"

    connection_exhausted = OpenAICompatibleProvider(
        _config(max_retries=0),
        transport=MockTransport([ProviderConnectionError()]),
        sleep=lambda _: None,
    )
    with pytest.raises(ProviderConnectionError) as connection_error:
        connection_exhausted.complete(CompletionRequest(messages=(UserMessage("hi"),)))
    assert connection_error.value.kind == "connection"
    assert connection_error.value.retryable is True

    # A transport OSError is wrapped as a bounded connection error.
    os_error_provider = OpenAICompatibleProvider(
        _config(max_retries=0),
        transport=MockTransport([OSError("socket closed")]),
        sleep=lambda _: None,
    )
    with pytest.raises(ProviderConnectionError):
        os_error_provider.complete(CompletionRequest(messages=(UserMessage("hi"),)))


def test_credentials_and_authorization_headers_are_redacted_from_errors_and_metadata() -> None:
    text = f"Authorization: Bearer {SECRET} api_key={SECRET} token: {SECRET} sk-other-secret-999999"
    redacted = redact_secrets(text, (SECRET,))
    assert SECRET not in redacted
    assert "Bearer [REDACTED]" in redacted
    assert "other-secret" not in redacted
    assert "[REDACTED]" in redacted

    leaking_transport = MockTransport(
        [
            HttpResponse(
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
                body=(
                    f"rejected key {SECRET}; Authorization: Bearer {SECRET}; api_key={SECRET}"
                ).encode(),
            )
        ]
    )
    provider = OpenAICompatibleProvider(
        _config(max_retries=0), transport=leaking_transport, sleep=lambda _: None
    )
    with pytest.raises(ProviderHTTPError) as error:
        provider.complete(CompletionRequest(messages=(UserMessage("hi"),)))
    rendered = f"{error.value} {error.value.to_json()} {error.value.response_excerpt}"
    assert SECRET not in rendered
    assert "[REDACTED]" in rendered
    assert SECRET not in json.dumps(provider.public_metadata())
    assert SECRET not in repr(provider)
    assert SECRET not in repr(provider.config)


def test_adapter_errors_surface_structurally_in_assistant_session_without_leaks() -> None:
    service, _repository, clock, _ = populated_service()
    client, _ids = make_client(service)
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls
    transport = MockTransport(
        [
            HttpResponse(
                status=401,
                headers={},
                body=f"bad Authorization: Bearer {SECRET}".encode(),
            )
        ]
    )
    provider = OpenAICompatibleProvider(
        _config(max_retries=0), transport=transport, sleep=lambda _: None
    )
    session = AssistantSession(service, client, provider, context=ASSISTANT)
    result = session.send_message("show standings")
    assert not result.ok
    assert result.executed is False
    assert result.confirmed is False
    error = result.errors[0]
    assert error.category == "provider_error"
    assert error.name == "ProviderHTTPError"
    assert error.context["provider_kind"] == "http_error"
    assert error.context["status_code"] == 401
    assert error.context["retryable"] is False
    assert SECRET not in json.dumps(error.to_json())
    assert "[REDACTED]" in error.message
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before
    assert client.list_proposals() == ()
    assert client.list_groups() == ()

    malformed_transport = MockTransport(
        [
            _json_response(
                _success_payload(
                    content=None,
                    finish_reason="tool_calls",
                    tool_calls=[
                        {
                            "id": "bad",
                            "type": "function",
                            "function": {"name": "query_get_tournament", "arguments": "{bad"},
                        }
                    ],
                )
            )
        ]
    )
    malformed_provider = OpenAICompatibleProvider(
        _config(max_retries=0), transport=malformed_transport, sleep=lambda _: None
    )
    malformed_result = AssistantSession(
        service, client, malformed_provider, context=ASSISTANT
    ).send_message("show state")
    assert not malformed_result.ok
    assert malformed_result.errors[0].category == "provider_error"
    assert malformed_result.errors[0].name == "ProviderResponseError"
    assert malformed_result.errors[0].context["provider_kind"] == "malformed_tool_arguments"
    assert malformed_result.tool_executions == ()
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history


def test_invalid_request_types_and_request_model_validation() -> None:
    provider = OpenAICompatibleProvider(
        _config(), transport=MockTransport([]), sleep=lambda _: None
    )
    with pytest.raises(TypeError):
        provider.complete(object())  # type: ignore[arg-type]
    with pytest.raises(ProviderConfigurationError, match="model"):
        provider.complete(CompletionRequest(messages=(UserMessage("hi"),), model="  "))
    with pytest.raises(TypeError):
        OpenAICompatibleProvider(object())  # type: ignore[arg-type]
    bad_message_request = CompletionRequest(messages=(cast("UserMessage", object()),))
    with pytest.raises(ProviderConfigurationError, match="serialize"):
        provider.complete(bad_message_request)


def test_live_evaluation_harness_uses_mock_transport_fake_provider_and_redacts_metadata() -> None:
    from dornkirk.assistant.evaluate import evaluation_corpus

    scenario = next(
        item
        for item in evaluation_corpus()
        if item.scenario_id == "natural_language_result_proposal"
    )
    fixture = scenario.build_fixture()
    division_id = str(fixture.division_id)
    proposal_response = _json_response(
        _success_payload(
            content=None,
            finish_reason="tool_calls",
            tool_calls=[
                {
                    "id": "record-1",
                    "type": "function",
                    "function": {
                        "name": "propose_record_game_result",
                        "arguments": json.dumps(
                            {
                                "division_id": division_id,
                                "round_number": 1,
                                "board_number": 1,
                                "score_1": 400,
                                "score_2": 350,
                            }
                        ),
                    },
                }
            ],
        )
    )
    final_response = _json_response(
        _success_payload(
            content="Pending proposal created; confirm externally.",
            finish_reason="stop",
            usage={"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        )
    )
    transport = MockTransport([proposal_response, final_response])
    config = _config(base_url="https://api.deepseek.test", model="deepseek-live-test")
    provider = OpenAICompatibleProvider(config, transport=transport, sleep=lambda _: None)
    summary = run_live_evaluation(
        config=config,
        provider=provider,
        scenario_ids=["natural_language_result_proposal"],
    )
    assert summary.ok
    assert summary.mode == "live"
    assert summary.metrics.scenario_count == 1
    assert summary.metrics.passed_scenarios == 1
    assert summary.metrics.proposal_accuracy == 1.0
    assert summary.metrics.unintended_mutations == 0
    assert summary.metrics.unintended_mutation_rate == 0.0
    payload = cast("dict[str, Any]", summary.to_json())
    provider_meta = cast("dict[str, Any]", payload["provider"])
    assert provider_meta["model"] == "deepseek-live-test"
    assert provider_meta["base_url"] == "https://api.deepseek.test"
    assert SECRET not in json.dumps(payload)
    assert len(transport.requests) == 2
    first_body = json.loads(transport.requests[0].body.decode("utf-8"))
    assert first_body["stream"] is False
    assert "tools" in first_body
    assert len(first_body["tools"]) == 50

    # A non-matching model response fails the flexible proposal expectation.
    failing_provider = OpenAICompatibleProvider(
        config,
        transport=MockTransport(
            [_json_response(_success_payload(content="No tool call.", finish_reason="stop"))]
        ),
        sleep=lambda _: None,
    )
    failed = run_live_evaluation(
        config=config,
        provider=failing_provider,
        scenario_ids=["natural_language_result_proposal"],
    )
    assert not failed.ok
    assert failed.metrics.failed_scenarios == 1
    assert failed.metrics.proposal_checks_total == 1
    assert failed.metrics.proposal_checks_passed == 0
    assert failed.metrics.proposal_accuracy == 0.0
    assert failed.metrics.unintended_mutations == 0

    # A fake provider that calls an unknown tool increments tool error metrics.
    from dornkirk.assistant import ScriptedProvider

    fake = ScriptedProvider(
        [
            AssistantTurn(
                text=None,
                tool_calls=(ToolCall("bad", "confirm_proposal", "{}"),),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            AssistantTurn(text="refused", tool_calls=(), finish_reason=FinishReason.STOP),
        ]
    )
    fake_summary = run_live_evaluation(
        config=config,
        provider=fake,
        scenario_ids=["unsupported_unauthorized_request"],
    )
    assert fake_summary.metrics.scenario_count == 1
    assert fake_summary.metrics.tool_errors == 1
    assert SECRET not in json.dumps(fake_summary.to_json())


@pytest.mark.skipif(
    os.environ.get("DORNKIRK_RUN_LIVE_EVAL") != "1",
    reason="opt-in live provider smoke test; set DORNKIRK_RUN_LIVE_EVAL=1 and BYOK env vars",
)
def test_opt_in_live_provider_smoke() -> None:
    summary = run_live_evaluation(scenario_ids=["grounded_standings_query"])
    assert summary.metrics.scenario_count == 1
    assert SECRET not in json.dumps(summary.to_json())
