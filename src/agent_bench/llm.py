"""LLM providers: deterministic mock, local Ollama, OpenAI-compatible servers, and Gemini.

Every provider takes chat messages and returns an ``LLMResponse``. Providers
with ``supports_native_tools`` also accept ``tools`` (``ToolSpec``
declarations) and report the model's function calls as
``LLMResponse.tool_calls`` instead of leaving the model to write them as text.
Without ``tools`` every request is exactly the plain chat request.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from types import TracebackType
from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from agent_bench.config import DEFAULT_OLLAMA_URL, ComputeConfig


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ToolSpec(BaseModel):
    """A tool declared to a provider's native function-calling API.

    ``parameters`` is a JSON Schema object. It never contains the
    runtime-injected ``agent_id`` parameter (see ``agent_bench.tool_schema``):
    the model is never invited to name an agent, and the runtime overrides
    any ``agent_id`` it sends anyway.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    description: str = ""
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )


class NativeToolCall(BaseModel):
    """One function call returned by a provider's native tool-calling API.

    ``error`` is set, and ``arguments`` left empty, when the provider's
    arguments could not be decoded into a JSON object: the agent reports that
    as a failed call the model can see, rather than the whole act crashing.
    """

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    call_id: str | None = None
    error: str | None = None


class LLMResponse(BaseModel):
    content: str
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    latency_ms: float = Field(ge=0.0)
    model: str
    # Native function calls; always empty when the request carried no tools.
    tool_calls: list[NativeToolCall] = Field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMProviderError(RuntimeError):
    """Raised when a provider cannot produce a response."""


class BaseLLMProvider(ABC):
    """An LLM backend.

    ``supports_native_tools`` says whether ``generate`` honours ``tools``.
    Callers pass ``tools`` only to providers that set it, so a provider written
    before native tool calling (without the parameter) keeps working.
    """

    supports_native_tools: bool = False

    def __init__(self, model: str) -> None:
        self.model = model

    @abstractmethod
    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
        tools: Sequence[ToolSpec] | None = None,
    ) -> LLMResponse: ...

    async def aclose(self) -> None:
        return None

    async def __aenter__(self) -> BaseLLMProvider:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


def count_mock_tokens(text: str) -> int:
    """Whitespace token count: a stable stand-in for a real tokenizer in tests."""
    return len(text.split())


class MockReply(BaseModel):
    """A scripted mock reply that may carry native tool calls as well as text."""

    content: str = ""
    tool_calls: list[NativeToolCall] = Field(default_factory=list)


class MockLLMProvider(BaseLLMProvider):
    """Offline provider with deterministic content, token counts, and latency.

    With ``responses`` set, replies cycle through that list; otherwise the reply
    echoes the last user message. ``latency_ms`` in the response is always the
    configured ``simulated_latency_ms`` (the provider also sleeps that long), so
    benchmarks built on the mock are reproducible.

    Native tool calling is off unless ``native_tools=True``, so every existing
    mock benchmark keeps its text-protocol prompts and results. When it is on,
    a ``MockReply``'s ``tool_calls`` are returned whenever the request carried
    tools (as a real server would), and ``tools_offered`` records the tools
    sent with each call.
    """

    def __init__(
        self,
        model: str = "mock-model",
        *,
        simulated_latency_ms: float = 5.0,
        responses: Sequence[str | MockReply] | None = None,
        native_tools: bool = False,
    ) -> None:
        super().__init__(model)
        if simulated_latency_ms < 0:
            raise ValueError("simulated_latency_ms must be >= 0")
        self.simulated_latency_ms = simulated_latency_ms
        self.supports_native_tools = native_tools
        self._responses = list(responses) if responses else None
        self.calls: list[list[ChatMessage]] = []
        self.tools_offered: list[list[ToolSpec] | None] = []

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
        tools: Sequence[ToolSpec] | None = None,
    ) -> LLMResponse:
        self.calls.append(list(messages))
        self.tools_offered.append(list(tools) if tools else None)
        native_calls: list[NativeToolCall] = []
        if self._responses:
            scripted = self._responses[(len(self.calls) - 1) % len(self._responses)]
            if isinstance(scripted, MockReply):
                content = scripted.content
                if tools:
                    native_calls = [c.model_copy(deep=True) for c in scripted.tool_calls]
            else:
                content = scripted
        else:
            last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
            content = f"[{self.model}] Acknowledged: {last_user}"
        words = content.split()
        if len(words) > max_output_tokens:
            # Only truncated replies are re-joined, so multi-line replies keep their lines.
            content = " ".join(words[:max_output_tokens])

        if self.simulated_latency_ms:
            await asyncio.sleep(self.simulated_latency_ms / 1000)

        return LLMResponse(
            content=content,
            prompt_tokens=sum(count_mock_tokens(m.content) for m in messages),
            completion_tokens=count_mock_tokens(content)
            + sum(count_mock_tokens(json.dumps(c.arguments)) + 1 for c in native_calls),
            latency_ms=self.simulated_latency_ms,
            model=self.model,
            tool_calls=native_calls,
        )


RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_S = 0.5
MAX_RETRY_AFTER_S = 30.0
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
ERROR_BODY_CHARS = 300


async def _post_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    json: Any,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> httpx.Response:
    """POST ``json``, retrying 429/5xx responses and timeouts with exponential backoff.

    Retry ``n`` (0-based) waits ``backoff_s * 2**n`` (0.5, 1, 2 s by default), or
    the server's ``Retry-After`` seconds when longer, capped at MAX_RETRY_AFTER_S.
    Returns the final response, whatever its status, for the caller to check;
    a timeout on the final attempt is re-raised.
    """
    for attempt in range(max_retries + 1):
        delay = backoff_s * 2**attempt
        try:
            response = await client.post(url, json=json)
        except httpx.TimeoutException:
            if attempt == max_retries:
                raise
        else:
            if response.status_code not in RETRYABLE_STATUS_CODES or attempt == max_retries:
                return response
            delay = max(delay, _retry_after_s(response))
        await sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def _retry_after_s(response: httpx.Response) -> float:
    try:
        return min(max(float(response.headers.get("retry-after", 0)), 0.0), MAX_RETRY_AFTER_S)
    except ValueError:  # an HTTP-date; fall back to our own backoff
        return 0.0


def _describe_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        body = exc.response.text[:ERROR_BODY_CHARS].strip()
        return f"HTTP {exc.response.status_code}" + (f": {body}" if body else "")
    return f"{type(exc).__name__}: {exc}"


def _openai_style_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    """``tools`` in the ``{"type": "function", "function": {...}}`` shape that
    OpenAI-compatible servers and Ollama's ``/api/chat`` share."""
    return [
        {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
            },
        }
        for spec in tools
    ]


def _decode_arguments(raw: Any) -> tuple[dict[str, Any], str | None]:
    """Function-call arguments as a dict, or ``({}, why)`` when they are unusable.

    OpenAI-compatible servers send a JSON *string*, which a model can get
    wrong (truncated output, a stray quote); Ollama and Gemini send an object.
    A missing or empty value means a call without arguments.
    """
    if raw is None or raw == "":
        return {}, None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            return {}, f"arguments are not valid JSON ({exc.msg} at char {exc.pos})"
    if not isinstance(raw, dict):
        return {}, f"arguments must be a JSON object, got {type(raw).__name__}"
    return raw, None


def _parse_openai_style_calls(raw_calls: Any) -> list[NativeToolCall]:
    """``[{"id"?, "function": {"name", "arguments"}}]`` as NativeToolCalls.

    Never raises: an entry without a usable name or arguments becomes a call
    with ``error`` set, so the model is told rather than the act failing.
    """
    if not isinstance(raw_calls, list):
        return []
    calls = []
    for raw in raw_calls:
        function = raw.get("function") if isinstance(raw, dict) else None
        if not isinstance(function, dict):
            calls.append(NativeToolCall(name="", error=f"malformed tool call: {raw!r}"[:300]))
            continue
        name = function.get("name")
        arguments, error = _decode_arguments(function.get("arguments"))
        if not isinstance(name, str) or not name:
            name, error = "", error or "tool call without a function name"
        call_id = raw.get("id")
        calls.append(
            NativeToolCall(
                name=name,
                arguments=arguments,
                call_id=str(call_id) if call_id else None,
                error=error,
            )
        )
    return calls


class _HTTPLLMProvider(BaseLLMProvider):
    """Shared plumbing for HTTP backends: one AsyncClient, retries, and a
    single retry on ``fallback_model`` once the primary model has failed."""

    backend: ClassVar[str] = "HTTP"
    supports_native_tools = True

    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        fallback_model: str | None = None,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
        headers: dict[str, str] | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    ) -> None:
        super().__init__(model)
        if max_retries < 0 or retry_backoff_s < 0:
            raise ValueError("max_retries and retry_backoff_s must be >= 0")
        self.fallback_model = fallback_model
        self.max_retries = max_retries
        self.retry_backoff_s = retry_backoff_s
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout, transport=transport, headers=headers
        )

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
        tools: Sequence[ToolSpec] | None = None,
    ) -> LLMResponse:
        specs = list(tools) if tools else None
        try:
            return await self._chat(self.model, messages, temperature, max_output_tokens, specs)
        except LLMProviderError:
            if not self.fallback_model:
                raise
            return await self._chat(
                self.fallback_model, messages, temperature, max_output_tokens, specs
            )

    async def _post_json(self, url: str, payload: dict[str, Any], model: str) -> tuple[Any, float]:
        """POST with retries; return the decoded body and the wall-clock latency in ms."""
        start = time.perf_counter()
        try:
            response = await _post_with_retry(
                self._client,
                url,
                json=payload,
                max_retries=self.max_retries,
                backoff_s=self.retry_backoff_s,
            )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMProviderError(
                f"{self.backend} request failed for model '{model}': {_describe_http_error(exc)}"
            ) from exc
        return data, (time.perf_counter() - start) * 1000

    @abstractmethod
    async def _chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        temperature: float,
        max_output_tokens: int,
        tools: list[ToolSpec] | None,
    ) -> LLMResponse: ...

    async def aclose(self) -> None:
        await self._client.aclose()


class OllamaLLMProvider(_HTTPLLMProvider):
    """Async client for a local Ollama server's ``/api/chat`` endpoint.

    Token counts come from Ollama's ``prompt_eval_count`` / ``eval_count``;
    latency is wall-clock time for the HTTP round trip, retries included. If the
    primary model call fails and ``fallback_model`` is set, the request is
    retried once on it. ``think`` is sent as Ollama's ``think`` flag (``None``
    omits it); the default ``False`` keeps thinking models from spending the
    whole output budget on hidden reasoning. Non-thinking models ignore it.
    """

    backend = "Ollama /api/chat"

    def __init__(
        self,
        model: str,
        *,
        base_url: str = DEFAULT_OLLAMA_URL,
        fallback_model: str | None = None,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
        think: bool | None = False,
    ) -> None:
        self.think = think
        super().__init__(
            model,
            base_url=base_url,
            fallback_model=fallback_model,
            timeout=timeout,
            transport=transport,
            max_retries=max_retries,
            retry_backoff_s=retry_backoff_s,
        )
        # Ollama's original llama2 and llama3 (3.0) tags have no native tool template;
        # llama3.1+, llama3.2+, qwen2.5+, qwen3+ and mistral do.
        norm = model.strip().lower()
        if norm in ("llama2", "llama3") or norm.startswith(("llama2:", "llama3:")):
            self.supports_native_tools = False

    async def _chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        temperature: float,
        max_output_tokens: int,
        tools: list[ToolSpec] | None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_output_tokens},
        }
        if self.think is not None:
            payload["think"] = self.think
        if tools:
            payload["tools"] = _openai_style_tools(tools)
        data, latency_ms = await self._post_json("/api/chat", payload, model)
        try:
            message = data["message"]
            content = message["content"]
        except (KeyError, TypeError) as exc:
            raise LLMProviderError(
                f"Malformed Ollama response for model '{model}': {data!r}"
            ) from exc

        return LLMResponse(
            content=content or "",
            # Ollama omits prompt_eval_count when the prompt is fully cached.
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            latency_ms=latency_ms,
            model=data.get("model", model),
            tool_calls=_parse_openai_style_calls(message.get("tool_calls")) if tools else [],
        )


class OpenAICompatibleProvider(_HTTPLLMProvider):
    """``POST {base_url}/chat/completions`` on any OpenAI-compatible server.

    Works with OpenAI, Groq, OpenRouter, vLLM and Ollama's ``/v1`` API.
    ``base_url`` defaults to ``$OPENAI_BASE_URL``, then the OpenAI API; the key
    comes from ``api_key`` or the ``api_key_env`` variable and is sent as a
    Bearer token (omitted when there is none, as a local vLLM needs). Token
    counts come from ``usage.prompt_tokens`` / ``usage.completion_tokens``.
    """

    backend = "OpenAI-compatible /chat/completions"

    def __init__(
        self,
        model: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        api_key_env: str = "OPENAI_API_KEY",
        fallback_model: str | None = None,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    ) -> None:
        api_key = api_key or os.environ.get(api_key_env)
        self.base_url = (
            base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL
        ).rstrip("/")
        super().__init__(
            model,
            base_url=self.base_url,
            fallback_model=fallback_model,
            timeout=timeout,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else None,
            max_retries=max_retries,
            retry_backoff_s=retry_backoff_s,
        )

    async def _chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        temperature: float,
        max_output_tokens: int,
        tools: list[ToolSpec] | None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "temperature": temperature,
            "max_tokens": max_output_tokens,
        }
        if tools:
            payload["tools"] = _openai_style_tools(tools)
        data, latency_ms = await self._post_json("chat/completions", payload, model)
        try:
            message = data["choices"][0]["message"]
            content = message.get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMProviderError(
                f"Malformed chat/completions response for model '{model}': {data!r}"
            ) from exc
        if isinstance(content, list):  # some servers return content parts
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        usage = data.get("usage") or {}
        native: list[NativeToolCall] = []
        if tools:
            native = _parse_openai_style_calls(message.get("tool_calls"))
            legacy = message.get("function_call")  # servers that predate ``tools``
            if not native and isinstance(legacy, dict):
                native = _parse_openai_style_calls([{"function": legacy}])
        return LLMResponse(
            content=str(content),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms,
            model=data.get("model") or model,
            tool_calls=native,
        )


class GeminiLLMProvider(_HTTPLLMProvider):
    """Google Gemini ``models/{model}:generateContent`` over REST.

    The key (``api_key`` or ``$GEMINI_API_KEY``) is sent in the
    ``x-goog-api-key`` header rather than the ``?key=`` query string, so it can
    never appear in an error message or a telemetry span. System messages
    become ``systemInstruction``; assistant turns use Gemini's ``model`` role.
    ``completion_tokens`` is ``candidatesTokenCount`` plus ``thoughtsTokenCount``,
    since Gemini 2.5 bills thinking tokens at the output rate.
    """

    backend = "Gemini generateContent"

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        api_key_env: str = "GEMINI_API_KEY",
        base_url: str = DEFAULT_GEMINI_BASE_URL,
        fallback_model: str | None = None,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    ) -> None:
        api_key = api_key or os.environ.get(api_key_env)
        if not api_key:
            raise LLMProviderError(f"Gemini needs an API key: set ${api_key_env}")
        super().__init__(
            model,
            base_url=base_url.rstrip("/"),
            fallback_model=fallback_model,
            timeout=timeout,
            transport=transport,
            headers={"x-goog-api-key": api_key},
            max_retries=max_retries,
            retry_backoff_s=retry_backoff_s,
        )

    async def _chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        temperature: float,
        max_output_tokens: int,
        tools: list[ToolSpec] | None,
    ) -> LLMResponse:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "model" if m.role == "assistant" else "user",
                    "parts": [{"text": m.content}],
                }
                for m in messages
                if m.role != "system"
            ],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_output_tokens},
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            payload["tools"] = [{"functionDeclarations": [gemini_function(t) for t in tools]}]
        name = model.removeprefix("models/")
        data, latency_ms = await self._post_json(f"models/{name}:generateContent", payload, model)
        try:
            candidate = data["candidates"][0]
        except (KeyError, IndexError, TypeError) as exc:
            feedback = data.get("promptFeedback") if isinstance(data, dict) else None
            reason = feedback.get("blockReason") if isinstance(feedback, dict) else None
            detail = f"prompt blocked ({reason})" if reason else f"no candidates: {data!r}"
            raise LLMProviderError(f"Gemini returned {detail} for model '{model}'") from exc
        parts = (candidate.get("content") or {}).get("parts") or []
        content = "".join(
            str(p.get("text", "")) for p in parts if isinstance(p, dict) and not p.get("thought")
        )
        usage = data.get("usageMetadata") or {}
        native: list[NativeToolCall] = []
        if tools:
            native = [
                _gemini_call(p["functionCall"])
                for p in parts
                if isinstance(p, dict) and "functionCall" in p
            ]
        return LLMResponse(
            content=content,
            prompt_tokens=int(usage.get("promptTokenCount") or 0),
            completion_tokens=int(usage.get("candidatesTokenCount") or 0)
            + int(usage.get("thoughtsTokenCount") or 0),
            latency_ms=latency_ms,
            model=data.get("modelVersion") or name,
            tool_calls=native,
        )


def _gemini_call(raw: Any) -> NativeToolCall:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
        return NativeToolCall(name="", error=f"malformed functionCall: {raw!r}"[:300])
    arguments, error = _decode_arguments(raw.get("args"))
    call_id = raw.get("id")
    return NativeToolCall(
        name=raw["name"],
        arguments=arguments,
        call_id=str(call_id) if call_id else None,
        error=error,
    )


# Gemini's function declarations take an OpenAPI 3.0 subset, not full JSON
# Schema: unknown keywords (additionalProperties, title, default, $ref, ...)
# fail the whole request with HTTP 400, so declarations keep only these.
_GEMINI_SCHEMA_KEYS = frozenset(
    {"description", "enum", "minItems", "maxItems", "minimum", "maximum"}
)
_GEMINI_TYPES = {
    "string": "STRING",
    "number": "NUMBER",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
    "object": "OBJECT",
}
_GEMINI_FORMATS = {
    "STRING": frozenset({"enum", "date-time"}),
    "INTEGER": frozenset({"int32", "int64"}),
    "NUMBER": frozenset({"float", "double"}),
}
_GEMINI_MAX_DEPTH = 12
_FREE_FORM_NOTE = "any JSON value"


def gemini_function(spec: ToolSpec) -> dict[str, Any]:
    """``spec`` as a Gemini ``functionDeclaration``.

    A tool without parameters gets no ``parameters`` at all: Gemini rejects an
    OBJECT schema whose ``properties`` is empty.
    """
    declaration: dict[str, Any] = {"name": spec.name, "description": spec.description}
    parameters = gemini_schema(spec.parameters)
    if parameters.get("type") == "OBJECT" and parameters.get("properties"):
        declaration["parameters"] = parameters
    return declaration


def gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A JSON Schema rewritten into the subset Gemini's function calling accepts.

    ``$ref`` is inlined from ``$defs``; ``X | None`` (``anyOf`` with a null
    branch, or a type list) becomes ``nullable``; a string ``const`` becomes a
    one-value ``enum``; non-string enums, unsupported formats and every other
    keyword are dropped; types are upper-cased. Free-form values (``Any``, a
    ``dict`` without declared properties, a recursive reference) cannot be
    expressed, since Gemini needs properties on every OBJECT, so they are
    declared as STRING with a note in the description. A top-level object
    without properties is returned as such for ``gemini_function`` to omit.
    """
    defs = schema.get("$defs") or schema.get("definitions") or {}
    defs = defs if isinstance(defs, dict) else {}
    if schema.get("type") == "object" and not schema.get("properties"):
        return {"type": "OBJECT"}
    return _gemini_node(schema, defs, (), 0)


def _gemini_node(
    node: Any, defs: dict[str, Any], seen: tuple[str, ...], depth: int
) -> dict[str, Any]:
    if not isinstance(node, dict) or depth > _GEMINI_MAX_DEPTH:
        return _free_form(None)
    node = dict(node)
    ref = node.pop("$ref", None)
    if isinstance(ref, str):
        ref_name = ref.rsplit("/", 1)[-1]
        if ref_name in seen or not isinstance(defs.get(ref_name), dict):
            return _free_form(node.get("description"))
        return _gemini_node({**defs[ref_name], **node}, defs, (*seen, ref_name), depth + 1)
    all_of = node.pop("allOf", None)
    if isinstance(all_of, list) and len(all_of) == 1 and isinstance(all_of[0], dict):
        return _gemini_node({**all_of[0], **node}, defs, seen, depth + 1)

    nullable = node.get("nullable") is True
    any_of = node.pop("anyOf", None) or node.pop("oneOf", None)
    if isinstance(any_of, list) and any_of:
        branches = [b for b in any_of if not (isinstance(b, dict) and b.get("type") == "null")]
        nullable = nullable or len(branches) < len(any_of)
        flag = {"nullable": True} if nullable else {}
        if len(branches) == 1 and isinstance(branches[0], dict):
            return _gemini_node({**branches[0], **node}, defs, seen, depth + 1) | flag
        if branches:
            out: dict[str, Any] = {}
            if isinstance(node.get("description"), str):
                out["description"] = node["description"]
            out["anyOf"] = [_gemini_node(b, defs, seen, depth + 1) for b in branches]
            return out | flag

    raw_type = node.get("type")
    if isinstance(raw_type, list):
        kinds = [t for t in raw_type if t != "null"]
        nullable = nullable or len(kinds) < len(raw_type)
        raw_type = kinds[0] if len(kinds) == 1 else None
    if isinstance(node.get("const"), str):
        node["enum"] = [node["const"]]
        raw_type = raw_type or "string"
    gemini_type = _GEMINI_TYPES.get(raw_type) if isinstance(raw_type, str) else None
    flag = {"nullable": True} if nullable else {}

    properties = node.get("properties")
    if gemini_type is None or (
        gemini_type == "OBJECT" and not (isinstance(properties, dict) and properties)
    ):
        return _free_form(node.get("description")) | flag

    out = {"type": gemini_type}
    out.update((k, v) for k, v in node.items() if k in _GEMINI_SCHEMA_KEYS)
    if "enum" in out and (
        gemini_type != "STRING"
        or not isinstance(out["enum"], list)
        or not all(isinstance(v, str) for v in out["enum"])
    ):
        del out["enum"]
    fmt = node.get("format")
    if isinstance(fmt, str) and fmt in _GEMINI_FORMATS.get(gemini_type, frozenset()):
        out["format"] = fmt
    if isinstance(properties, dict) and gemini_type == "OBJECT":
        out["properties"] = {
            key: _gemini_node(sub, defs, seen, depth + 1) for key, sub in properties.items()
        }
        required = [r for r in node.get("required") or [] if r in out["properties"]]
        if required:
            out["required"] = required
    elif gemini_type == "ARRAY":
        out["items"] = _gemini_node(node.get("items", {}), defs, seen, depth + 1)
    return out | flag


def _free_form(description: Any) -> dict[str, Any]:
    if isinstance(description, str) and description:
        return {"type": "STRING", "description": f"{description} ({_FREE_FORM_NOTE})"}
    return {"type": "STRING", "description": "Any JSON value"}


async def list_gemini_models(
    api_key: str,
    *,
    base_url: str = DEFAULT_GEMINI_BASE_URL,
    timeout: float = 15.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """Names of the models this key may call with ``generateContent``, sorted.

    Pages through ``GET models``. Raises LLMProviderError on an HTTP error, so a
    key rejected by AI Studio (for example a Vertex AI credential) fails loudly
    with the server's message instead of returning an empty list.
    """
    names: list[str] = []
    params: dict[str, str] = {"pageSize": "1000"}
    async with httpx.AsyncClient(
        base_url=base_url.rstrip("/") + "/",
        headers={"x-goog-api-key": api_key},
        timeout=timeout,
        transport=transport,
    ) as client:
        while True:
            try:
                response = await client.get("models", params=params)
                response.raise_for_status()
                data = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise LLMProviderError(
                    f"Gemini model listing failed: {_describe_http_error(exc)}"
                ) from exc
            for model in data.get("models") or []:
                if "generateContent" in (model.get("supportedGenerationMethods") or []):
                    names.append(str(model.get("name", "")).removeprefix("models/"))
            token = data.get("nextPageToken")
            if not token:
                return sorted(n for n in names if n)
            params["pageToken"] = token


def create_llm_provider(compute: ComputeConfig) -> BaseLLMProvider:
    if compute.provider == "ollama":
        return OllamaLLMProvider(
            compute.primary_model,
            base_url=compute.base_url,
            fallback_model=compute.fallback_model,
            think=compute.think,
        )
    # Profiles written for Ollama carry its URL; cloud providers ignore it.
    custom_url = compute.base_url if compute.base_url != DEFAULT_OLLAMA_URL else None
    if compute.provider == "openai":
        return OpenAICompatibleProvider(
            compute.primary_model,
            base_url=custom_url,
            api_key_env=compute.api_key_env or "OPENAI_API_KEY",
            fallback_model=compute.fallback_model,
        )
    if compute.provider == "gemini":
        return GeminiLLMProvider(
            compute.primary_model,
            base_url=custom_url or DEFAULT_GEMINI_BASE_URL,
            api_key_env=compute.api_key_env or "GEMINI_API_KEY",
            fallback_model=compute.fallback_model,
        )
    return MockLLMProvider(compute.primary_model)
