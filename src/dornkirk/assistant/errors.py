"""Assistant-core error types independent of any model provider or UI."""

from dornkirk.application.errors import ApplicationError


class AssistantError(ApplicationError):
    """Base class for assistant-core failures."""


class UnknownToolError(AssistantError):
    """No generated or reference tool exists with the requested name."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.tool_name = name
        self.operation = name
        super().__init__(f"Unknown assistant tool {name!r}.")


class ScriptedProviderExhaustedError(AssistantError):
    """A scripted provider was asked for more turns than its script contains."""

    def __init__(self, count: int) -> None:
        self.count = count
        super().__init__(f"Scripted provider exhausted after {count} turn(s).")


class UnknownResultHandleError(AssistantError):
    """No full tool result exists for the requested handle."""

    def __init__(self, handle: str) -> None:
        self.handle = handle
        super().__init__(f"Unknown full tool result handle {handle!r}.")


class ProviderError(AssistantError):
    """Base class for bounded, credential-safe hosted provider failures."""

    def __init__(
        self,
        message: str,
        *,
        kind: str = "provider_error",
        retryable: bool = False,
        status_code: int | None = None,
    ) -> None:
        self.kind = kind
        self.retryable = retryable
        self.status_code = status_code
        self.provider_error_kind = kind
        super().__init__(message)

    def to_json(self) -> dict[str, object]:
        """Return structured metadata without request headers or credentials."""
        return {
            "kind": self.kind,
            "retryable": self.retryable,
            "status_code": self.status_code,
            "message": str(self),
        }


class ProviderConfigurationError(ProviderError):
    """BYOK provider configuration is missing or invalid."""

    def __init__(self, message: str) -> None:
        super().__init__(message, kind="configuration", retryable=False)


class ProviderHTTPError(ProviderError):
    """The endpoint returned a non-2xx HTTP status."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        retryable: bool,
        response_excerpt: str = "",
    ) -> None:
        self.response_excerpt = response_excerpt
        super().__init__(
            message,
            kind="http_error",
            retryable=retryable,
            status_code=status_code,
        )


class ProviderTimeoutError(ProviderError):
    """The endpoint request timed out or was interrupted by a timeout."""

    def __init__(self, message: str = "LLM provider request timed out.") -> None:
        super().__init__(message, kind="timeout", retryable=True)


class ProviderConnectionError(ProviderError):
    """The endpoint could not be reached because of a network/connection failure."""

    def __init__(self, message: str = "Could not connect to LLM provider endpoint.") -> None:
        super().__init__(message, kind="connection", retryable=True)


class ProviderResponseError(ProviderError):
    """The endpoint response could not be decoded into one bounded assistant turn."""

    def __init__(self, message: str, *, kind: str = "invalid_response") -> None:
        super().__init__(message, kind=kind, retryable=False)


__all__ = [
    "AssistantError",
    "ProviderConfigurationError",
    "ProviderConnectionError",
    "ProviderError",
    "ProviderHTTPError",
    "ProviderResponseError",
    "ProviderTimeoutError",
    "ScriptedProviderExhaustedError",
    "UnknownResultHandleError",
    "UnknownToolError",
]
