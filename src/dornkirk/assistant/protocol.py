"""Provider-independent types for a non-streaming chat-plus-tools loop.

The protocol intentionally contains no network, SDK, credential, filesystem, or
engine dependency. A provider receives immutable messages and tool definitions
and returns one assistant turn containing assistant text and zero or more tool
calls whose arguments are raw JSON text. Runtime tool execution is deliberately
separate from the provider; tools never confirm or execute proposals.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, runtime_checkable

from dornkirk.application.schemas import JsonObject


class ToolKind(StrEnum):
    """The safety/behavior category of one assistant-exposed tool."""

    QUERY = "query"
    PROPOSAL = "proposal"
    REFERENCE = "reference"
    WORKFLOW = "workflow"


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """One tool exposed to a model with a JSON-compatible input schema."""

    name: str
    description: str
    input_schema: JsonObject
    kind: ToolKind = ToolKind.QUERY
    operation: str | None = None

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("tool name must not be empty")
        if not self.description or not self.description.strip():
            raise ValueError(f"tool {self.name!r} description must not be empty")
        if not isinstance(self.input_schema, dict):
            raise TypeError("tool input_schema must be a JSON object mapping")


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One model-requested tool invocation carrying raw JSON argument text."""

    id: str
    name: str
    arguments_json: str

    def __post_init__(self) -> None:
        if not self.id or not self.id.strip():
            raise ValueError("tool call id must not be empty")
        if not self.name or not self.name.strip():
            raise ValueError("tool call name must not be empty")
        if not isinstance(self.arguments_json, str):
            raise TypeError("tool call arguments_json must be a string")


@dataclass(frozen=True, slots=True)
class SystemMessage:
    """A system instruction message supplied to the model."""

    content: str


@dataclass(frozen=True, slots=True)
class UserMessage:
    """A user request message supplied to the model."""

    content: str


@dataclass(frozen=True, slots=True)
class AssistantMessage:
    """A prior assistant turn, including zero or more tool calls."""

    text: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolResultMessage:
    """A bounded tool result returned to the model for one tool call."""

    tool_call_id: str
    tool_name: str
    content: str

    def __post_init__(self) -> None:
        if not self.tool_call_id or not self.tool_call_id.strip():
            raise ValueError("tool result call id must not be empty")
        if not self.tool_name or not self.tool_name.strip():
            raise ValueError("tool result tool name must not be empty")
        if not isinstance(self.content, str):
            raise TypeError("tool result content must be a string")


type ProviderMessage = SystemMessage | UserMessage | AssistantMessage | ToolResultMessage


class FinishReason(StrEnum):
    """Provider-reported reason for ending one non-streaming completion."""

    STOP = "stop"
    TOOL_CALLS = "tool_calls"
    LENGTH = "length"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Usage:
    """Optional token accounting reported by a provider."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    def __post_init__(self) -> None:
        for label, value in (
            ("input_tokens", self.input_tokens),
            ("output_tokens", self.output_tokens),
            ("total_tokens", self.total_tokens),
        ):
            if value is not None and (isinstance(value, bool) or value < 0):
                raise ValueError(f"{label} must be a non-negative integer or None")


@dataclass(frozen=True, slots=True)
class AssistantTurn:
    """One provider response: assistant text and zero or more tool calls."""

    text: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: FinishReason | None = None
    usage: Usage | None = None


@dataclass(frozen=True, slots=True)
class CompletionRequest:
    """Non-streaming chat-plus-tools request sent to one provider."""

    messages: tuple[ProviderMessage, ...]
    tools: tuple[ToolDefinition, ...] = ()
    model: str | None = None
    metadata: JsonObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "messages", tuple(self.messages))
        object.__setattr__(self, "tools", tuple(self.tools))


@runtime_checkable
class Provider(Protocol):
    """Minimal provider boundary for one non-streaming completion call."""

    def complete(self, request: CompletionRequest) -> AssistantTurn: ...


# Clearing aliases used by callers that prefer response/chat-turn terminology.
ModelResponse = AssistantTurn
ModelTurn = AssistantTurn
ChatResponse = AssistantTurn

__all__ = [
    "AssistantMessage",
    "AssistantTurn",
    "ChatResponse",
    "CompletionRequest",
    "FinishReason",
    "ModelResponse",
    "ModelTurn",
    "Provider",
    "ProviderMessage",
    "SystemMessage",
    "ToolCall",
    "ToolDefinition",
    "ToolKind",
    "ToolResultMessage",
    "Usage",
    "UserMessage",
]
