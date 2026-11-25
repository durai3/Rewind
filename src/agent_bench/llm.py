"""LLM provider abstraction with deterministic mock and local Ollama backends."""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from types import TracebackType
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from agent_bench.config import ComputeConfig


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
        content = " ".join(content.split()[:max_output_tokens])

        if self.simulated_latency_ms:
            await asyncio.sleep(self.simulated_latency_ms / 1000)

        return LLMResponse(
            content=content,
            prompt_tokens=sum(count_mock_tokens(m.content) for m in messages),
            completion_tokens=count_mock_tokens(content),
            latency_ms=self.simulated_latency_ms,
            model=self.model,
        )


class OllamaLLMProvider(BaseLLMProvider):
    """Async client for a local Ollama server's ``/api/chat`` endpoint.

    Token counts come from Ollama's ``prompt_eval_count`` / ``eval_count``;
    latency is wall-clock time for the HTTP round trip. If the primary model
    call fails and ``fallback_model`` is set, the request is retried once on it.
    """

    def __init__(
        self,
        model: str,
        *,
        base_url: str = "http://localhost:11434",
        fallback_model: str | None = None,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(model)
        self.fallback_model = fallback_model
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport)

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
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_output_tokens},
        }
        start = time.perf_counter()
        try:
            response = await self._client.post("/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMProviderError(f"Ollama /api/chat failed for model '{model}': {exc}") from exc
        latency_ms = (time.perf_counter() - start) * 1000

        try:
            content = data["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise LLMProviderError(f"Malformed Ollama response for model '{model}': {data!r}") from exc

        return LLMResponse(
            content=content,
            # Ollama omits prompt_eval_count when the prompt is fully cached.
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            latency_ms=latency_ms,
            model=data.get("model", model),
        )

    async def aclose(self) -> None:
        await self._client.aclose()


def create_llm_provider(compute: ComputeConfig) -> BaseLLMProvider:
    if compute.provider == "ollama":
        return OllamaLLMProvider(
            compute.primary_model,
            base_url=compute.base_url,
            fallback_model=compute.fallback_model,
        )
    return MockLLMProvider(compute.primary_model)
