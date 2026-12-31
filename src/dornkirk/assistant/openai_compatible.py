"""Stdlib BYOK OpenAI-compatible non-streaming chat/tool-calling adapter.

This module is the only assistant module that talks to a hosted endpoint. It uses
``urllib``/``json`` from the standard library only, performs one non-streaming
``/chat/completions`` request per provider turn, and never confirms, executes, or
persists anything. Credentials come from the configured API key (optionally via
environment variables) and are excluded from reprs, metadata summaries, and error
messages; request headers are redacted in transport diagnostics.

The HTTP transport and sleep function are injectable so unit tests exercise every
translation, retry, timeout, malformed-response, and redaction path without any
network access or API key.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol, cast, runtime_checkable

from dornkirk.assistant.errors import (
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from dornkirk.assistant.protocol import (
    AssistantMessage,
    AssistantTurn,
    CompletionRequest,
    FinishReason,
    ProviderMessage,
    SystemMessage,
    ToolCall,
    ToolDefinition,
    ToolResultMessage,
    Usage,
    UserMessage,
)

ENV_BASE_URL = "DORNKIRK_LLM_BASE_URL"
ENV_CHAT_COMPLETIONS_URL = "DORNKIRK_LLM_CHAT_COMPLETIONS_URL"
ENV_MODEL = "DORNKIRK_LLM_MODEL"
ENV_API_KEY = "DORNKIRK_LLM_API_KEY"
ENV_TIMEOUT_SECONDS = "DORNKIRK_LLM_TIMEOUT_SECONDS"
ENV_MAX_RETRIES = "DORNKIRK_LLM_MAX_RETRIES"
ENV_RETRY_BACKOFF_SECONDS = "DORNKIRK_LLM_RETRY_BACKOFF_SECONDS"
ENV_MAX_RETRY_BACKOFF_SECONDS = "DORNKIRK_LLM_MAX_RETRY_BACKOFF_SECONDS"

MAX_RESPONSE_BYTES = 2_000_000
MAX_ERROR_EXCERPT_CHARS = 240
_REDACTED = "[REDACTED]"
_TRANSIENT_STATUSES = frozenset({408, 425, 429})
_BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_AUTHORIZATION_PATTERN = re.compile(
    r"(?i)\b(authorization)(\s*[:=]\s*)(?:(bearer)\s+)?"
    r"(\"[^\"]*\"|'[^']*'|\[REDACTED\]|[^\s,}\]]+)"
)
_SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|token)(\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|\[REDACTED\]|[^\s,}\]]+)"
)
_OPENAI_KEY_PATTERN = re.compile(r"\bsk-[A-Za-z0-9_-]{6,}\b")


def _redact_assignment(match: re.Match[str], *, has_bearer: bool) -> str:
    prefix = f"{match.group(1)}{match.group(2)}"
    value_group = 4 if has_bearer else 3
    value = match.group(value_group)
    if value == _REDACTED:
        return match.group(0)
    bearer = f"{match.group(3)} " if has_bearer and match.group(3) else ""
    return f"{prefix}{bearer}{_REDACTED}"


def redact_secrets(text: str, secrets: tuple[str, ...] | list[str] = ()) -> str:
    """Redact configured secret values, bearer tokens, and key-like assignments."""
    redacted = text
    for secret in sorted((item for item in secrets if item), key=len, reverse=True):
        redacted = redacted.replace(secret, _REDACTED)
    redacted = _AUTHORIZATION_PATTERN.sub(
        lambda match: _redact_assignment(match, has_bearer=True), redacted
    )
    redacted = _BEARER_PATTERN.sub(f"Bearer {_REDACTED}", redacted)
    redacted = _SECRET_ASSIGNMENT_PATTERN.sub(
        lambda match: _redact_assignment(match, has_bearer=False), redacted
    )
    return _OPENAI_KEY_PATTERN.sub(_REDACTED, redacted)


def _public_url(url: str) -> str:
    """Return a URL identifier with userinfo/query/fragment removed."""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if parsed.port is not None:
        host = f"{host}:{parsed.port}"
    path = parsed.path.rstrip("/")
    if parsed.scheme and host:
        return f"{parsed.scheme}://{host}{path}"
    return redact_secrets(parsed.path)


@dataclass(frozen=True, slots=True)
class OpenAICompatibleConfig:
    """BYOK configuration for one OpenAI-compatible chat-completions endpoint.

    ``chat_completions_url`` overrides the URL derived from ``base_url`` (for
    endpoints that do not live at ``<base_url>/chat/completions``). The API key is
    excluded from ``repr`` and is never included in public metadata.
    """

    base_url: str
    model: str
    api_key: str = field(repr=False)
    chat_completions_url: str | None = None
    timeout_seconds: float = 60.0
    max_retries: int = 2
    retry_backoff_seconds: float = 0.5
    max_retry_backoff_seconds: float = 8.0

    def __post_init__(self) -> None:
        if not isinstance(self.base_url, str) or not self.base_url.strip():
            raise ProviderConfigurationError("BYOK base URL must not be empty.")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ProviderConfigurationError("BYOK model name must not be empty.")
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise ProviderConfigurationError("BYOK API key must not be empty.")
        if self.chat_completions_url is not None and (
            not isinstance(self.chat_completions_url, str) or not self.chat_completions_url.strip()
        ):
            raise ProviderConfigurationError("Chat completions URL must be a non-empty string.")
        endpoint = self.endpoint_url
        parsed = urllib.parse.urlsplit(endpoint)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ProviderConfigurationError(
                "BYOK endpoint must be an http:// or https:// URL with a host."
            )
        try:
            _ = parsed.port
        except ValueError:
            raise ProviderConfigurationError("BYOK endpoint has an invalid port.") from None
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ProviderConfigurationError("timeout_seconds must be a positive finite number.")
        if (
            isinstance(self.max_retries, bool)
            or not isinstance(self.max_retries, int)
            or self.max_retries < 0
        ):
            raise ProviderConfigurationError("max_retries must be an integer >= 0.")
        if (
            isinstance(self.retry_backoff_seconds, bool)
            or not isinstance(self.retry_backoff_seconds, (int, float))
            or not math.isfinite(self.retry_backoff_seconds)
            or self.retry_backoff_seconds < 0
        ):
            raise ProviderConfigurationError(
                "retry_backoff_seconds must be a non-negative finite number."
            )
        if (
            isinstance(self.max_retry_backoff_seconds, bool)
            or not isinstance(self.max_retry_backoff_seconds, (int, float))
            or not math.isfinite(self.max_retry_backoff_seconds)
            or self.max_retry_backoff_seconds < 0
        ):
            raise ProviderConfigurationError(
                "max_retry_backoff_seconds must be a non-negative finite number."
            )
        if self.max_retry_backoff_seconds < self.retry_backoff_seconds:
            raise ProviderConfigurationError(
                "max_retry_backoff_seconds must be >= retry_backoff_seconds."
            )

    @property
    def endpoint_url(self) -> str:
        """The exact chat-completions URL used for requests."""
        if self.chat_completions_url is not None:
            return self.chat_completions_url.strip()
        return f"{self.base_url.rstrip('/')}/chat/completions"

    def public_metadata(self) -> dict[str, str]:
        """Credential-free provider metadata safe for logs/evaluation summaries."""
        return {
            "provider": "openai_compatible",
            "base_url": _public_url(self.base_url),
            "endpoint_url": _public_url(self.endpoint_url),
            "model": self.model,
        }


def _parse_env_float(
    environ: Mapping[str, str],
    name: str,
    default: float,
    *,
    positive: bool,
) -> float:
    raw = environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ProviderConfigurationError(f"{name} must be a number.") from None
    if not math.isfinite(value) or (positive and value <= 0) or (not positive and value < 0):
        qualifier = "positive finite" if positive else "non-negative finite"
        raise ProviderConfigurationError(f"{name} must be a {qualifier} number.")
    return value


def _parse_env_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ProviderConfigurationError(f"{name} must be an integer.") from None
    if value < 0:
        raise ProviderConfigurationError(f"{name} must be an integer >= 0.")
    return value


def load_openai_compatible_config(
    environ: Mapping[str, str] | None = None,
) -> OpenAICompatibleConfig:
    """Load BYOK configuration from environment variables.

    Required: ``DORNKIRK_LLM_BASE_URL``, ``DORNKIRK_LLM_MODEL``,
    ``DORNKIRK_LLM_API_KEY``. Optional: ``DORNKIRK_LLM_CHAT_COMPLETIONS_URL``,
    ``DORNKIRK_LLM_TIMEOUT_SECONDS``, ``DORNKIRK_LLM_MAX_RETRIES``,
    ``DORNKIRK_LLM_RETRY_BACKOFF_SECONDS``,
    ``DORNKIRK_LLM_MAX_RETRY_BACKOFF_SECONDS``. Error messages list only variable
    names, never values.
    """
    source = os.environ if environ is None else environ
    base_url = source.get(ENV_BASE_URL, "").strip()
    model = source.get(ENV_MODEL, "").strip()
    api_key = source.get(ENV_API_KEY, "").strip()
    missing = [
        name
        for name, value in (
            (ENV_BASE_URL, base_url),
            (ENV_MODEL, model),
            (ENV_API_KEY, api_key),
        )
        if not value
    ]
    if missing:
        raise ProviderConfigurationError(
            "Missing required BYOK LLM environment variable(s): "
            + ", ".join(missing)
            + ". Set the base URL, model, and API key outside the repository."
        )
    chat_url_raw = source.get(ENV_CHAT_COMPLETIONS_URL, "").strip()
    timeout = _parse_env_float(source, ENV_TIMEOUT_SECONDS, 60.0, positive=True)
    max_retries = _parse_env_int(source, ENV_MAX_RETRIES, 2)
    retry_backoff = _parse_env_float(source, ENV_RETRY_BACKOFF_SECONDS, 0.5, positive=False)
    max_retry_backoff = _parse_env_float(source, ENV_MAX_RETRY_BACKOFF_SECONDS, 8.0, positive=True)
    return OpenAICompatibleConfig(
        base_url=base_url,
        model=model,
        api_key=api_key,
        chat_completions_url=chat_url_raw or None,
        timeout_seconds=timeout,
        max_retries=max_retries,
        retry_backoff_seconds=retry_backoff,
        max_retry_backoff_seconds=max_retry_backoff,
    )


# Clearing alias with an explicit environment-focused name.
load_config_from_env = load_openai_compatible_config


@dataclass(frozen=True, slots=True)
class HttpRequest:
    """One bounded HTTP request; headers/body are hidden from repr."""

    method: str
    url: str
    headers: Mapping[str, str] = field(repr=False)
    body: bytes = field(repr=False)
    timeout_seconds: float = 60.0


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """One HTTP response returned by an injectable transport."""

    status: int
    headers: Mapping[str, str]
    body: bytes


@runtime_checkable
class HttpTransport(Protocol):
    """Minimal synchronous HTTP transport boundary used by the provider."""

    def send(self, request: HttpRequest) -> HttpResponse: ...


def _decode_body(body: bytes) -> str:
    return body.decode("utf-8", errors="replace")


def _read_limited(stream: object, limit: int) -> bytes:
    read = getattr(stream, "read", None)
    if not callable(read):
        return b""
    raw = cast(Callable[[int], object], read)(limit + 1)
    if not isinstance(raw, bytes):
        return b""
    if len(raw) > limit:
        raise ProviderResponseError("LLM provider response body exceeded the size limit.")
    return raw


class UrllibHttpTransport:
    """Default stdlib ``urllib.request`` transport (no third-party SDK)."""

    def send(self, request: HttpRequest) -> HttpResponse:
        http_request = urllib.request.Request(
            request.url,
            data=request.body,
            headers=dict(request.headers),
            method=request.method,
        )
        try:
            with urllib.request.urlopen(http_request, timeout=request.timeout_seconds) as response:
                body = _read_limited(response, MAX_RESPONSE_BYTES)
                headers = {str(key): str(value) for key, value in response.headers.items()}
                status = cast(int, response.status)
                return HttpResponse(status=status, headers=headers, body=body)
        except urllib.error.HTTPError as error:
            body = _read_limited(error, MAX_RESPONSE_BYTES)
            headers = (
                {str(key): str(value) for key, value in error.headers.items()}
                if error.headers is not None
                else {}
            )
            return HttpResponse(status=int(error.code), headers=headers, body=body)
        except TimeoutError:
            raise ProviderTimeoutError() from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise ProviderTimeoutError() from None
            raise ProviderConnectionError() from None
        except OSError:
            raise ProviderConnectionError() from None


def _mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ProviderResponseError(f"LLM provider response field {label} must be a JSON object.")
    raw = cast("Mapping[object, object]", value)
    return {str(key): item for key, item in raw.items()}


def _extract_usage(payload: Mapping[str, object]) -> Usage | None:
    raw_usage = payload.get("usage")
    if raw_usage is None:
        return None
    usage = _mapping(raw_usage, "usage")

    def token(label: str, source: str) -> int | None:
        value = usage.get(source)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ProviderResponseError(
                f"LLM provider response field usage.{source} ({label}) must be a "
                "non-negative integer or null."
            )
        return value

    return Usage(
        input_tokens=token("input_tokens", "prompt_tokens"),
        output_tokens=token("output_tokens", "completion_tokens"),
        total_tokens=token("total_tokens", "total_tokens"),
    )


def _parse_tool_call_arguments(raw: object, *, index: int, name: str) -> str:
    if not isinstance(raw, str):
        raise ProviderResponseError(
            f"LLM provider tool call {index} ({name!r}) arguments must be a JSON string.",
            kind="malformed_tool_call",
        )
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        excerpt = redact_secrets(raw[:120])
        raise ProviderResponseError(
            f"LLM provider tool call {index} ({name!r}) had malformed JSON arguments: {excerpt!r}.",
            kind="malformed_tool_arguments",
        ) from None
    if not isinstance(parsed, dict):
        raise ProviderResponseError(
            f"LLM provider tool call {index} ({name!r}) arguments must decode to a JSON object.",
            kind="malformed_tool_arguments",
        )
    return raw


def _map_tool_calls(raw_calls: object) -> tuple[ToolCall, ...]:
    if raw_calls is None:
        return ()
    if not isinstance(raw_calls, list):
        raise ProviderResponseError(
            "LLM provider response field choice.message.tool_calls must be an array."
        )
    calls: list[ToolCall] = []
    for index, raw_call in enumerate(raw_calls):
        call = _mapping(raw_call, f"choice.message.tool_calls[{index}]")
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ProviderResponseError(
                f"LLM provider tool call {index} is missing a non-empty id.",
                kind="malformed_tool_call",
            )
        call_type = call.get("type")
        if call_type is not None and call_type != "function":
            raise ProviderResponseError(
                f"LLM provider tool call {index} has unsupported type {call_type!r}.",
                kind="malformed_tool_call",
            )
        function = _mapping(call.get("function"), f"choice.message.tool_calls[{index}].function")
        name = function.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ProviderResponseError(
                f"LLM provider tool call {index} is missing a non-empty function name.",
                kind="malformed_tool_call",
            )
        arguments_json = _parse_tool_call_arguments(
            function.get("arguments"), index=index, name=name
        )
        calls.append(ToolCall(id=call_id, name=name, arguments_json=arguments_json))
    return tuple(calls)


def _map_finish_reason(raw: object, *, has_tool_calls: bool) -> FinishReason:
    if raw is None:
        return FinishReason.TOOL_CALLS if has_tool_calls else FinishReason.STOP
    if not isinstance(raw, str):
        raise ProviderResponseError("LLM provider response finish_reason must be a string.")
    mapping = {
        "stop": FinishReason.STOP,
        "tool_calls": FinishReason.TOOL_CALLS,
        "function_call": FinishReason.TOOL_CALLS,
        "length": FinishReason.LENGTH,
        "error": FinishReason.ERROR,
        "content_filter": FinishReason.ERROR,
    }
    try:
        return mapping[raw]
    except KeyError:
        raise ProviderResponseError(
            f"LLM provider response had unsupported finish_reason {raw!r}."
        ) from None


def map_openai_response(payload: object) -> AssistantTurn:
    """Map one decoded OpenAI-compatible chat-completions response to AssistantTurn."""
    body = _mapping(payload, "response")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderResponseError(
            "LLM provider response field choices must be a non-empty array."
        )
    choice = _mapping(choices[0], "choices[0]")
    message = _mapping(choice.get("message"), "choices[0].message")
    raw_content = message.get("content")
    if raw_content is None:
        text: str | None = None
    elif isinstance(raw_content, str):
        text = raw_content
    else:
        raise ProviderResponseError(
            "LLM provider response field choices[0].message.content must be a string or null."
        )
    tool_calls = _map_tool_calls(message.get("tool_calls"))
    finish_reason = _map_finish_reason(choice.get("finish_reason"), has_tool_calls=bool(tool_calls))
    usage = _extract_usage(body)
    return AssistantTurn(
        text=text,
        tool_calls=tool_calls,
        finish_reason=finish_reason,
        usage=usage,
    )


def _message_to_json(message: ProviderMessage) -> dict[str, object]:
    if isinstance(message, SystemMessage):
        return {"role": "system", "content": message.content}
    if isinstance(message, UserMessage):
        return {"role": "user", "content": message.content}
    if isinstance(message, AssistantMessage):
        payload: dict[str, object] = {
            "role": "assistant",
            "content": "" if message.text is None else message.text,
        }
        if message.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": call.arguments_json,
                    },
                }
                for call in message.tool_calls
            ]
        return payload
    if isinstance(message, ToolResultMessage):
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": message.content,
        }
    raise TypeError(f"unsupported provider message type: {type(message).__name__}")


def _tool_to_json(tool: ToolDefinition) -> dict[str, object]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.input_schema,
        },
    }


def build_openai_request_payload(
    request: CompletionRequest,
    *,
    model: str,
) -> dict[str, object]:
    """Map one provider-independent CompletionRequest to chat-completions JSON."""
    payload: dict[str, object] = {
        "model": model,
        "stream": False,
        "messages": [_message_to_json(message) for message in request.messages],
    }
    if request.tools:
        payload["tools"] = [_tool_to_json(tool) for tool in request.tools]
    return payload


class OpenAICompatibleProvider:
    """Non-streaming OpenAI-compatible provider with bounded retries and redaction."""

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        *,
        transport: HttpTransport | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        if not isinstance(config, OpenAICompatibleConfig):
            raise TypeError("config must be an OpenAICompatibleConfig")
        self._config = config
        self._transport: HttpTransport = UrllibHttpTransport() if transport is None else transport
        self._sleep: Callable[[float], None] = time.sleep if sleep is None else sleep

    @property
    def config(self) -> OpenAICompatibleConfig:
        """The configured provider settings (repr hides the API key)."""
        return self._config

    def public_metadata(self) -> dict[str, str]:
        """Return credential-free model/endpoint metadata."""
        return self._config.public_metadata()

    def _redact(self, text: str) -> str:
        return redact_secrets(text, (self._config.api_key,))

    def _excerpt(self, body: bytes) -> str:
        text = self._redact(_decode_body(body))
        text = " ".join(text.split())
        if len(text) > MAX_ERROR_EXCERPT_CHARS:
            return text[:MAX_ERROR_EXCERPT_CHARS] + "..."
        return text

    def _backoff(self, retry_index: int) -> float:
        base = self._config.retry_backoff_seconds
        cap = self._config.max_retry_backoff_seconds
        return float(min(cap, base * (2**retry_index)))

    def _send_with_retries(self, http_request: HttpRequest) -> HttpResponse:
        max_retries = self._config.max_retries
        for attempt in range(max_retries + 1):
            try:
                response = self._transport.send(http_request)
            except ProviderError as exc:
                if not exc.retryable or attempt >= max_retries:
                    raise
                self._sleep(self._backoff(attempt))
                continue
            except TimeoutError:
                if attempt >= max_retries:
                    raise ProviderTimeoutError() from None
                self._sleep(self._backoff(attempt))
                continue
            except urllib.error.URLError as exc:
                if attempt >= max_retries:
                    if isinstance(exc.reason, TimeoutError):
                        raise ProviderTimeoutError() from None
                    raise ProviderConnectionError() from None
                self._sleep(self._backoff(attempt))
                continue
            except OSError:
                if attempt >= max_retries:
                    raise ProviderConnectionError() from None
                self._sleep(self._backoff(attempt))
                continue

            if 200 <= response.status < 300:
                return response
            retryable = response.status in _TRANSIENT_STATUSES or 500 <= response.status < 600
            excerpt = self._excerpt(response.body)
            detail = f" ({excerpt})" if excerpt else ""
            http_error = ProviderHTTPError(
                f"LLM provider request failed with HTTP status {response.status}{detail}.",
                status_code=response.status,
                retryable=retryable,
                response_excerpt=excerpt,
            )
            if not retryable or attempt >= max_retries:
                raise http_error
            self._sleep(self._backoff(attempt))
        # Unreachable: the loop either returns or raises on the last attempt.
        raise ProviderConnectionError("LLM provider request attempts were exhausted.")

    def complete(self, request: CompletionRequest) -> AssistantTurn:
        """Perform one non-streaming chat-completions turn."""
        if not isinstance(request, CompletionRequest):
            raise TypeError(f"expected CompletionRequest, got {type(request).__name__}")
        model = request.model if request.model is not None else self._config.model
        if not isinstance(model, str) or not model.strip():
            raise ProviderConfigurationError("Completion request model must not be empty.")
        try:
            payload = build_openai_request_payload(request, model=model)
            body = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
        except (TypeError, ValueError) as error:
            raise ProviderConfigurationError(
                f"Could not serialize chat-completions request: {type(error).__name__}."
            ) from None
        http_request = HttpRequest(
            method="POST",
            url=self._config.endpoint_url,
            headers={
                "Authorization": f"Bearer {self._config.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            body=body,
            timeout_seconds=self._config.timeout_seconds,
        )
        response = self._send_with_retries(http_request)
        if len(response.body) > MAX_RESPONSE_BYTES:
            raise ProviderResponseError("LLM provider response body exceeded the size limit.")
        try:
            decoded = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            excerpt = self._excerpt(response.body)
            raise ProviderResponseError(
                f"LLM provider returned invalid JSON (status {response.status}): {excerpt!r}.",
                kind="invalid_json",
            ) from None
        return map_openai_response(decoded)


__all__ = [
    "ENV_API_KEY",
    "ENV_BASE_URL",
    "ENV_CHAT_COMPLETIONS_URL",
    "ENV_MAX_RETRIES",
    "ENV_MAX_RETRY_BACKOFF_SECONDS",
    "ENV_MODEL",
    "ENV_RETRY_BACKOFF_SECONDS",
    "ENV_TIMEOUT_SECONDS",
    "HttpRequest",
    "HttpResponse",
    "HttpTransport",
    "OpenAICompatibleConfig",
    "OpenAICompatibleProvider",
    "UrllibHttpTransport",
    "build_openai_request_payload",
    "load_config_from_env",
    "load_openai_compatible_config",
    "map_openai_response",
    "redact_secrets",
]
