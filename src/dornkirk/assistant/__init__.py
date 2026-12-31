"""Provider-independent assistant core: tools, decoding, bounds, and runtime.

The core is provider-independent and contains no provider SDK, SQLite access,
shell, filesystem, TUI, or model-confirmation capability. Tools generated from the
E6 registry plus deterministic reference tools can query current state, resolve
references, or create pending proposals only. The opt-in BYOK OpenAI-compatible
adapter uses stdlib HTTP/JSON in its own module; the evaluation harness runs
deterministically offline and makes live calls only when explicitly requested.
"""

from typing import TYPE_CHECKING

from dornkirk.assistant.bounding import (
    BoundedJson,
    BoundsConfig,
    TruncationEvent,
    bound_json,
)
from dornkirk.assistant.decoding import (
    decode_operation_input,
    decode_tool_call_arguments,
    decode_value,
    parse_json_arguments,
)
from dornkirk.assistant.errors import (
    AssistantError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderTimeoutError,
    ScriptedProviderExhaustedError,
    UnknownResultHandleError,
    UnknownToolError,
)
from dornkirk.assistant.fake import FakeProvider, ScriptedProvider
from dornkirk.assistant.openai_compatible import (
    HttpRequest,
    HttpResponse,
    HttpTransport,
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
    UrllibHttpTransport,
    build_openai_request_payload,
    load_config_from_env,
    load_openai_compatible_config,
    map_openai_response,
    redact_secrets,
)
from dornkirk.assistant.protocol import (
    AssistantMessage,
    AssistantTurn,
    ChatResponse,
    CompletionRequest,
    FinishReason,
    ModelResponse,
    ModelTurn,
    Provider,
    ProviderMessage,
    SystemMessage,
    ToolCall,
    ToolDefinition,
    ToolKind,
    ToolResultMessage,
    Usage,
    UserMessage,
)
from dornkirk.assistant.runtime import (
    UNTRUSTED_DATA_NOTICE,
    ToolExecutionResult,
    ToolRuntime,
)
from dornkirk.assistant.serialization import (
    canonical_json,
    classify_error,
    diagnostic_to_json,
    error_to_json,
    json_dumps,
    proposal_preview_to_json,
    to_json_value,
)
from dornkirk.assistant.session import (
    ASSISTANT_SYSTEM_INSTRUCTIONS,
    AssistantBoardConflict,
    AssistantClarification,
    AssistantContext,
    AssistantErrorCategory,
    AssistantSession,
    AssistantSessionBounds,
    AssistantSessionContext,
    AssistantToolExecution,
    AssistantTurnError,
    AssistantTurnResult,
    PendingGroupInfo,
    PendingProposalInfo,
    QueryArtifact,
    SessionBounds,
    build_session_instructions,
)
from dornkirk.assistant.tools import (
    FOCUS_HUD_TOOL,
    LIST_DIVISION_CANDIDATES_TOOL,
    LIST_PLAYER_CANDIDATES_TOOL,
    RESOLVE_DIVISION_TOOL,
    RESOLVE_PLAYER_TOOL,
    START_TOURNAMENT_TOOL,
    ListDivisionCandidatesInput,
    ListPlayerCandidatesInput,
    ResolveDivisionToolInput,
    ResolvePlayerToolInput,
    ToolCatalog,
    default_tool_catalog,
    generate_tools,
    proposal_tool_name,
    query_tool_name,
)

if TYPE_CHECKING:
    from dornkirk.assistant.evaluate import (
        EvaluationCheck,
        EvaluationFixture,
        EvaluationMetrics,
        EvaluationScenario,
        EvaluationScenarioResult,
        EvaluationSummary,
        ExpectedProposal,
        ScenarioExpectations,
        evaluation_corpus,
        run_live_evaluation,
        run_offline_evaluation,
        scenario_corpus,
    )


_EVALUATION_EXPORTS = frozenset(
    {
        "EvaluationCheck",
        "EvaluationFixture",
        "EvaluationMetrics",
        "EvaluationScenario",
        "EvaluationScenarioResult",
        "EvaluationSummary",
        "ExpectedProposal",
        "ScenarioExpectations",
        "evaluation_corpus",
        "run_live_evaluation",
        "run_offline_evaluation",
        "scenario_corpus",
    }
)


def __getattr__(name: str) -> object:
    if name in _EVALUATION_EXPORTS:
        import dornkirk.assistant.evaluate as evaluation

        return getattr(evaluation, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ASSISTANT_SYSTEM_INSTRUCTIONS",
    "FOCUS_HUD_TOOL",
    "LIST_DIVISION_CANDIDATES_TOOL",
    "LIST_PLAYER_CANDIDATES_TOOL",
    "RESOLVE_DIVISION_TOOL",
    "RESOLVE_PLAYER_TOOL",
    "START_TOURNAMENT_TOOL",
    "UNTRUSTED_DATA_NOTICE",
    "AssistantBoardConflict",
    "AssistantClarification",
    "AssistantContext",
    "AssistantError",
    "AssistantErrorCategory",
    "AssistantMessage",
    "AssistantSession",
    "AssistantSessionBounds",
    "AssistantSessionContext",
    "AssistantToolExecution",
    "AssistantTurn",
    "AssistantTurnError",
    "AssistantTurnResult",
    "BoundedJson",
    "BoundsConfig",
    "ChatResponse",
    "CompletionRequest",
    "EvaluationCheck",
    "EvaluationFixture",
    "EvaluationMetrics",
    "EvaluationScenario",
    "EvaluationScenarioResult",
    "EvaluationSummary",
    "ExpectedProposal",
    "FakeProvider",
    "FinishReason",
    "HttpRequest",
    "HttpResponse",
    "HttpTransport",
    "ListDivisionCandidatesInput",
    "ListPlayerCandidatesInput",
    "ModelResponse",
    "ModelTurn",
    "OpenAICompatibleConfig",
    "OpenAICompatibleProvider",
    "PendingGroupInfo",
    "PendingProposalInfo",
    "Provider",
    "ProviderConfigurationError",
    "ProviderConnectionError",
    "ProviderError",
    "ProviderHTTPError",
    "ProviderMessage",
    "ProviderResponseError",
    "ProviderTimeoutError",
    "QueryArtifact",
    "ResolveDivisionToolInput",
    "ResolvePlayerToolInput",
    "ScenarioExpectations",
    "ScriptedProvider",
    "ScriptedProviderExhaustedError",
    "SessionBounds",
    "SystemMessage",
    "ToolCall",
    "ToolCatalog",
    "ToolDefinition",
    "ToolExecutionResult",
    "ToolKind",
    "ToolResultMessage",
    "ToolRuntime",
    "TruncationEvent",
    "UnknownResultHandleError",
    "UnknownToolError",
    "UrllibHttpTransport",
    "Usage",
    "UserMessage",
    "bound_json",
    "build_openai_request_payload",
    "build_session_instructions",
    "canonical_json",
    "classify_error",
    "decode_operation_input",
    "decode_tool_call_arguments",
    "decode_value",
    "default_tool_catalog",
    "diagnostic_to_json",
    "error_to_json",
    "evaluation_corpus",
    "generate_tools",
    "json_dumps",
    "load_config_from_env",
    "load_openai_compatible_config",
    "map_openai_response",
    "parse_json_arguments",
    "proposal_preview_to_json",
    "proposal_tool_name",
    "query_tool_name",
    "redact_secrets",
    "run_live_evaluation",
    "run_offline_evaluation",
    "scenario_corpus",
    "to_json_value",
]
