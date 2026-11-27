"""Adapter for CrewAI crews and agents (or anything shaped like them).

``crewai`` is never imported. The adapter accepts:

* a ``Crew`` (``kickoff_async(inputs=...)`` / ``kickoff(inputs=...)``); the
  message is passed as ``inputs[input_key]``, so the crew's task
  descriptions should reference ``{input}`` (or the key you choose),
* an ``Agent`` (``kickoff_async(messages)`` / ``kickoff(messages)``),
* any sync or async callable ``fn(message) -> str | output``.

Install ``crewai`` to build real crews.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Mapping
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, Tracer

from agent_bench.adapters.base import BaseAgentAdapter, estimate_tokens
from agent_bench.adapters.langgraph_adapter import _field, _preview
from agent_bench.agent import TRACER_NAME, AgentMessage

DEFAULT_INPUT_KEY = "input"


def output_text(output: Any) -> str:
    """Text of a ``CrewOutput`` / ``LiteAgentOutput`` (``.raw``), a dict with
    ``raw``/``output``/``content``/``text``, or anything ``str()``-able."""
    if isinstance(output, str):
        return output
    for key in ("raw", "output", "content", "text"):
        value = _field(output, key)
        if value is not None:
            return str(value)
    return "" if isinstance(output, Mapping) else str(output)


def output_usage(output: Any) -> tuple[int, int] | None:
    """(prompt, completion) tokens from ``token_usage`` (Crew) or
    ``usage_metrics`` (Agent), if reported. CrewAI zero-fills untracked usage,
    so all-zero counts are treated as unreported."""
    for key in ("token_usage", "usage_metrics"):
        usage = _field(output, key)
        if usage and _field(usage, "prompt_tokens") is not None:
            counts = (
                int(_field(usage, "prompt_tokens") or 0),
                int(_field(usage, "completion_tokens") or 0),
            )
            return counts if any(counts) else None
    return None


def _llm_model(agent: Any) -> str | None:
    llm = _field(agent, "llm")
    if isinstance(llm, str):
        return llm
    model = _field(llm, "model") if llm is not None else None
    return model if isinstance(model, str) else None


class CrewAIAdapter(BaseAgentAdapter):
    """Runs a CrewAI crew or agent as a topology participant.

    Each ``act`` kicks the target off once with the message, reads the reply
    from the output's ``raw`` text, and records an ``agent.act`` span. Token
    counts come from the output's usage metrics; when none are reported, both
    counts are estimated from characters and the span says
    ``token_source="estimated"``.

    The crew brings its own agents, tasks, and tools; ``role_description``
    defaults to the agent's ``goal`` (or ``role``).
    """

    adapter_type = "crewai"

    def __init__(
        self,
        agent_id: str,
        target: Any,
        *,
        role_description: str = "",
        model: str | None = None,
        input_key: str = DEFAULT_INPUT_KEY,
        tracer: Tracer | None = None,
    ) -> None:
        kickoff = getattr(target, "kickoff_async", None) or getattr(target, "kickoff", None)
        if not callable(kickoff) and not callable(target):
            raise TypeError("target must provide kickoff_async()/kickoff() or be callable")
        super().__init__(
            agent_id,
            role_description=role_description
            or str(_field(target, "goal", None) or _field(target, "role", None) or ""),
            tracer=tracer or trace.get_tracer(TRACER_NAME),
        )
        self.target = target
        self.input_key = input_key
        self._method = kickoff if callable(kickoff) else target
        self._takes_inputs = _accepts(self._method, "inputs")
        agents = _field(target, "agents", None) or [target]
        self.model = model or _llm_model(agents[0]) or self.adapter_type

    async def act(
        self, message: str, sender_id: str = "SYSTEM", run_id: str = "default"
    ) -> AgentMessage:
        assert self.tracer is not None
        with self.tracer.start_as_current_span("agent.act") as span:
            span.set_attributes(
                {
                    "run_id": run_id,
                    "agent_id": self.agent_id,
                    "sender_id": sender_id,
                    "adapter_type": self.adapter_type,
                    "model": self.model,
                    "input_preview": _preview(message),
                }
            )
            start = time.perf_counter()
            output = await self._kickoff(message)
            latency_ms = (time.perf_counter() - start) * 1000

            if output is None:
                raise ValueError(f"crew for {self.agent_id} returned no output")
            content = output_text(output)

            usage = output_usage(output)
            if usage:
                prompt_tokens, completion_tokens = usage
                token_source = "reported"
            else:
                prompt_tokens = estimate_tokens(message)
                completion_tokens = estimate_tokens(content)
                token_source = "estimated"

            span.set_attributes(
                {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "latency_ms": latency_ms,
                    "token_source": token_source,
                    "output_preview": _preview(content),
                }
            )
            span.set_status(Status(StatusCode.OK))
            ctx = span.get_span_context()
            return AgentMessage(
                run_id=run_id,
                sender_id=self.agent_id,
                recipient_id=sender_id,
                content=content,
                model=self.model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
                trace_id=format(ctx.trace_id, "032x") if ctx.is_valid else None,
                span_id=format(ctx.span_id, "016x") if ctx.is_valid else None,
            )

    async def _kickoff(self, message: str) -> Any:
        if self._takes_inputs:
            call = lambda: self._method(inputs={self.input_key: message})  # noqa: E731
        else:
            call = lambda: self._method(message)  # noqa: E731
        if _is_async(self._method):
            return await call()
        result = await asyncio.to_thread(call)
        return await result if inspect.isawaitable(result) else result


def _accepts(method: Any, name: str) -> bool:
    try:
        return name in inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False


def _is_async(method: Any) -> bool:
    return inspect.iscoroutinefunction(method) or inspect.iscoroutinefunction(
        getattr(method, "__call__", None)
    )


class FakeCrew:
    """Minimal CrewAI-Crew-shaped object for tests and demos (no crewai needed).

    ``kickoff_async(inputs)`` returns a CrewOutput-like object. ``reply`` maps
    ``inputs["input"]`` to the reply text; ``usage`` (prompt, completion) is
    reported as ``token_usage`` when given, otherwise zero-filled as CrewAI
    does when usage is untracked.
    """

    def __init__(
        self,
        reply: Any = None,
        *,
        usage: tuple[int, int] | None = None,
        input_key: str = DEFAULT_INPUT_KEY,
    ) -> None:
        self.reply = reply or (lambda text: f"crew saw: {text}")
        self.usage = usage or (0, 0)
        self.input_key = input_key
        self.calls: list[dict[str, Any]] = []

    async def kickoff_async(self, inputs: dict[str, Any] | None = None) -> Any:
        inputs = inputs or {}
        self.calls.append(inputs)
        await asyncio.sleep(0)
        prompt, completion = self.usage
        return _FakeCrewOutput(
            raw=self.reply(str(inputs.get(self.input_key, ""))),
            token_usage={
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": prompt + completion,
            },
        )


class _FakeCrewOutput:
    def __init__(self, raw: str, token_usage: dict[str, int]) -> None:
        self.raw = raw
        self.token_usage = token_usage

    def __str__(self) -> str:
        return self.raw
