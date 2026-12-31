"""Deterministic scripted/fake provider for tests and offline TUI scenarios.

The fake provider only replays scripted assistant turns or delegates to a
callable supplied by the caller. It contains no engine calculations, filesystem
or network access, API-key handling, or confirm/execute capability.
"""

from collections.abc import Callable, Sequence

from dornkirk.assistant.errors import ScriptedProviderExhaustedError
from dornkirk.assistant.protocol import AssistantTurn, CompletionRequest

type ScriptedHandler = Callable[[CompletionRequest], AssistantTurn]


class ScriptedProvider:
    """A deterministic provider replaying turns or calling a script function."""

    def __init__(self, script: Sequence[AssistantTurn] | ScriptedHandler) -> None:
        self._requests: list[CompletionRequest] = []
        self._index = 0
        if callable(script):
            self._turns: tuple[AssistantTurn, ...] | None = None
            self._handler: ScriptedHandler | None = script
        else:
            self._turns = tuple(script)
            self._handler = None
            for index, turn in enumerate(self._turns):
                if not isinstance(turn, AssistantTurn):
                    raise TypeError(
                        f"scripted turn {index} must be an AssistantTurn, got {type(turn).__name__}"
                    )

    @classmethod
    def from_turns(cls, turns: Sequence[AssistantTurn]) -> "ScriptedProvider":
        """Build a provider that replays ``turns`` in order."""
        return cls(turns)

    @classmethod
    def from_callable(cls, handler: ScriptedHandler) -> "ScriptedProvider":
        """Build a provider backed by a deterministic callable."""
        return cls(handler)

    @property
    def requests(self) -> tuple[CompletionRequest, ...]:
        """Requests received so far in call order."""
        return tuple(self._requests)

    @property
    def remaining(self) -> int | None:
        """Number of unplayed scripted turns, or ``None`` for a callable provider."""
        if self._turns is None:
            return None
        return len(self._turns) - self._index

    def complete(self, request: CompletionRequest) -> AssistantTurn:
        if not isinstance(request, CompletionRequest):
            raise TypeError(f"expected CompletionRequest, got {type(request).__name__}")
        self._requests.append(request)
        if self._handler is not None:
            turn = self._handler(request)
        else:
            assert self._turns is not None
            if self._index >= len(self._turns):
                raise ScriptedProviderExhaustedError(len(self._turns))
            turn = self._turns[self._index]
            self._index += 1
        if not isinstance(turn, AssistantTurn):
            raise TypeError(f"provider must return AssistantTurn, got {type(turn).__name__}")
        return turn


FakeProvider = ScriptedProvider

__all__ = [
    "FakeProvider",
    "ScriptedHandler",
    "ScriptedProvider",
]
