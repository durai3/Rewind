"""LLM providers: deterministic mock, local Ollama, OpenAI-compatible servers, and Gemini."""

from __future__ import annotations

import asyncio
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from types import TracebackType
from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, Field

from agent_bench.config import DEFAULT_OLLAMA_URL, ComputeConfig


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class LLMResponse(BaseModel):
    content: str
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    latency_ms: float = Field(ge=0.0)
    model: str

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMProviderError(RuntimeError):
    """Raised when a provider cannot produce a response."""


class BaseLLMProvider(ABC):
    def __init__(self, model: str) -> None:
        self.model = model

    @abstractmethod
    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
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


class MockLLMProvider(BaseLLMProvider):
    """Offline provider with deterministic content, token counts, and latency.

    With ``responses`` set, replies cycle through that list; otherwise the reply
    echoes the last user message. ``latency_ms`` in the response is always the
    configured ``simulated_latency_ms`` (the provider also sleeps that long), so
    benchmarks built on the mock are reproducible.
    """

    def __init__(
        self,
        model: str = "mock-model",
        *,
        simulated_latency_ms: float = 5.0,
        responses: Sequence[str] | None = None,
    ) -> None:
        super().__init__(model)
        if simulated_latency_ms < 0:
            raise ValueError("simulated_latency_ms must be >= 0")
        self.simulated_latency_ms = simulated_latency_ms
        self._responses = list(responses) if responses else None
        self.calls: list[list[ChatMessage]] = []

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
    ) -> LLMResponse:
        self.calls.append(list(messages))
        if self._responses:
            content = self._responses[(len(self.calls) - 1) % len(self._responses)]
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
            completion_tokens=count_mock_tokens(content),
            latency_ms=self.simulated_latency_ms,
            model=self.model,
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


class _HTTPLLMProvider(BaseLLMProvider):
    """Shared plumbing for HTTP backends: one AsyncClient, retries, and a
    single retry on ``fallback_model`` once the primary model has failed."""

    backend: ClassVar[str] = "HTTP"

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
    ) -> LLMResponse:
        try:
            return await self._chat(self.model, messages, temperature, max_output_tokens)
        except LLMProviderError:
            if not self.fallback_model:
                raise
            return await self._chat(self.fallback_model, messages, temperature, max_output_tokens)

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

    async def _chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        temperature: float,
        max_output_tokens: int,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_output_tokens},
        }
        if self.think is not None:
            payload["think"] = self.think
        data, latency_ms = await self._post_json("/api/chat", payload, model)
        try:
            content = data["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise LLMProviderError(
                f"Malformed Ollama response for model '{model}': {data!r}"
            ) from exc

        return LLMResponse(
            content=content,
            # Ollama omits prompt_eval_count when the prompt is fully cached.
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            latency_ms=latency_ms,
            model=data.get("model", model),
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
    ) -> LLMResponse:
        payload = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "temperature": temperature,
            "max_tokens": max_output_tokens,
        }
        data, latency_ms = await self._post_json("chat/completions", payload, model)
        try:
            content = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMProviderError(
                f"Malformed chat/completions response for model '{model}': {data!r}"
            ) from exc
        if isinstance(content, list):  # some servers return content parts
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        usage = data.get("usage") or {}
        return LLMResponse(
            content=str(content),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms,
            model=data.get("model") or model,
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
        return LLMResponse(
            content=content,
            prompt_tokens=int(usage.get("promptTokenCount") or 0),
            completion_tokens=int(usage.get("candidatesTokenCount") or 0)
            + int(usage.get("thoughtsTokenCount") or 0),
            latency_ms=latency_ms,
            model=data.get("modelVersion") or name,
        )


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
