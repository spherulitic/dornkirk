from dataclasses import FrozenInstanceError

import pytest

from dornkirk.assistant import (
    AssistantMessage,
    AssistantTurn,
    CompletionRequest,
    FakeProvider,
    FinishReason,
    Provider,
    ScriptedProvider,
    ScriptedProviderExhaustedError,
    SystemMessage,
    ToolCall,
    ToolDefinition,
    ToolKind,
    ToolResultMessage,
    Usage,
    UserMessage,
)


def _definition() -> ToolDefinition:
    return ToolDefinition(
        name="query_get_tournament",
        description="Read-only query",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        kind=ToolKind.QUERY,
        operation="get_tournament",
    )


def test_provider_protocol_types_are_frozen_and_validate_core_fields() -> None:
    call = ToolCall(id="call-1", name="query_get_tournament", arguments_json="{}")
    definition = _definition()
    request = CompletionRequest(
        messages=(
            SystemMessage("be safe"),
            UserMessage("show standings"),
            AssistantMessage("checking", (call,)),
            ToolResultMessage("call-1", "query_get_tournament", '{"ok":true}'),
        ),
        tools=(definition,),
        model="fake-model",
    )
    assert request.model == "fake-model"
    assert request.tools == (definition,)
    assert not hasattr(call, "confirm")
    assert not hasattr(definition, "execute")

    with pytest.raises(FrozenInstanceError):
        call.name = "changed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        request.model = "changed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        definition.description = "changed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        Usage(input_tokens=1).input_tokens = 2  # type: ignore[misc]

    with pytest.raises(ValueError, match="tool name"):
        ToolDefinition(name=" ", description="x", input_schema={})
    with pytest.raises(ValueError, match="description"):
        ToolDefinition(name="x", description="", input_schema={})
    with pytest.raises(ValueError, match="tool call id"):
        ToolCall(id="", name="x", arguments_json="{}")
    with pytest.raises(ValueError, match="tool call name"):
        ToolCall(id="1", name=" ", arguments_json="{}")
    with pytest.raises(ValueError, match="input_tokens"):
        Usage(input_tokens=-1)


def test_provider_request_accepts_messages_without_tools_and_usage_metadata() -> None:
    request = CompletionRequest(messages=(UserMessage("hello"),))
    assert request.tools == ()
    assert request.metadata == {}
    usage = Usage(input_tokens=10, output_tokens=20, total_tokens=30)
    turn = AssistantTurn(
        text="hello",
        tool_calls=(),
        finish_reason=FinishReason.STOP,
        usage=usage,
    )
    assert turn.finish_reason is FinishReason.STOP
    assert turn.usage == usage
    assert turn.tool_calls == ()


def test_scripted_provider_replays_turns_records_requests_and_is_provider() -> None:
    turns = (
        AssistantTurn(
            text=None,
            tool_calls=(ToolCall("c1", "query_get_tournament", "{}"),),
            finish_reason=FinishReason.TOOL_CALLS,
        ),
        AssistantTurn(text="done", finish_reason=FinishReason.STOP),
    )
    provider = ScriptedProvider(turns)
    assert isinstance(provider, Provider)
    assert provider.remaining == 2
    request = CompletionRequest(messages=(UserMessage("go"),), tools=(_definition(),))
    first = provider.complete(request)
    assert first == turns[0]
    assert provider.remaining == 1
    assert provider.requests == (request,)
    second = provider.complete(request)
    assert second == turns[1]
    assert provider.remaining == 0
    requests_after: tuple[CompletionRequest, ...] = provider.requests
    assert requests_after == (request, request)
    with pytest.raises(ScriptedProviderExhaustedError) as exhausted:
        provider.complete(request)
    assert exhausted.value.count == 2
    assert FakeProvider is ScriptedProvider


def test_scripted_provider_callable_interpreter_is_deterministic_and_offline() -> None:
    seen: list[str] = []

    def interpret(request: CompletionRequest) -> AssistantTurn:
        seen.append(
            request.messages[-1].content if hasattr(request.messages[-1], "content") else ""
        )
        return AssistantTurn(
            text=f"turn-{len(seen)}",
            tool_calls=(),
            finish_reason=FinishReason.STOP,
        )

    provider = ScriptedProvider.from_callable(interpret)
    request = CompletionRequest(messages=(UserMessage("one"),))
    assert provider.complete(request).text == "turn-1"
    assert provider.complete(request).text == "turn-2"
    requests_after: tuple[CompletionRequest, ...] = provider.requests
    assert requests_after == (request, request)
    assert provider.remaining is None
    assert seen == ["one", "one"]


def test_scripted_provider_rejects_wrong_input_and_script_types() -> None:
    with pytest.raises(TypeError):
        ScriptedProvider([object()])  # type: ignore[list-item]
    provider = ScriptedProvider([AssistantTurn(text="ok")])
    with pytest.raises(TypeError):
        provider.complete(object())  # type: ignore[arg-type]
    bad = ScriptedProvider.from_callable(lambda request: object())  # type: ignore[arg-type,return-value]
    with pytest.raises(TypeError, match="AssistantTurn"):
        bad.complete(CompletionRequest(messages=()))
