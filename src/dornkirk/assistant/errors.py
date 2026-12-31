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


__all__ = [
    "AssistantError",
    "ScriptedProviderExhaustedError",
    "UnknownResultHandleError",
    "UnknownToolError",
]
