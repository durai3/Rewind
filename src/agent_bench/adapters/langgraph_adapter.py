"""Adapter for LangGraph compiled graphs (or anything shaped like one).

``langgraph`` is never imported: any object with ``ainvoke(state)`` or
``invoke(state)`` that takes and returns a ``{"messages": [...]}`` state
works, including a real ``CompiledStateGraph``. Install the optional extra
(``pip install -e ".[langgraph]"``) to build real graphs.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, Tracer

from agent_bench.adapters.base import BaseAgentAdapter, estimate_tokens
from agent_bench.agent import PREVIEW_CHARS, TRACER_NAME, AgentMessage


@runtime_checkable
class AsyncGraph(Protocol):
    async def ainvoke(self, input: Any, *args: Any, **kwargs: Any) -> Any: ...


@runtime_checkable
class SyncGraph(Protocol):
    def invoke(self, input: Any, *args: Any, **kwargs: Any) -> Any: ...


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a LangChain message object or a plain dict."""
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def message_text(message: Any) -> str:
    """Text of a message: str content, or the text parts of content blocks."""
    if isinstance(message, str):
        return message
    content = _field(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, Sequence):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif _field(block, "type") == "text":
                parts.append(str(_field(block, "text", "")))
        return "".join(parts)
    return str(content)


def _is_ai(message: Any) -> bool:
    kind = _field(message, "type") or _field(message, "role")
    return kind in ("ai", "assistant", "AIMessage", "AIMessageChunk")


def message_usage(message: Any) -> tuple[int, int] | None:
    """(prompt, completion) tokens from LangChain message metadata, if reported.

    Checks ``usage_metadata`` (LangChain standard), then the provider-specific
    ``response_metadata`` shapes for OpenAI, Anthropic, and Ollama.
    """
    usage = _field(message, "usage_metadata")
    if usage and _field(usage, "input_tokens") is not None:
        return int(_field(usage, "input_tokens") or 0), int(_field(usage, "output_tokens") or 0)
    meta = _field(message, "response_metadata") or {}
    for key, prompt_key, completion_key in (
        ("token_usage", "prompt_tokens", "completion_tokens"),  # OpenAI
        ("usage", "input_tokens", "output_tokens"),  # Anthropic
    ):
        block = _field(meta, key)
        if block and _field(block, prompt_key) is not None:
            return int(_field(block, prompt_key) or 0), int(_field(block, completion_key) or 0)
    if _field(meta, "prompt_eval_count") is not None:  # Ollama
        return int(_field(meta, "prompt_eval_count") or 0), int(_field(meta, "eval_count") or 0)
    return None


def _model_name(message: Any) -> str | None:
    meta = _field(message, "response_metadata") or {}
    return _field(meta, "model_name") or _field(meta, "model")


class LangGraphAdapter(BaseAgentAdapter):
    """Runs a LangGraph agent as a topology participant.

    Each ``act`` sends ``{"messages": [system?, user]}`` (dict messages, which
    LangGraph coerces to LangChain messages), reads the reply from the last
    message of the returned state, and records an ``agent.act`` span. Token
    counts come from the AI messages the graph produced, summed across steps;
    when none report usage, both counts are estimated from characters and the
    span says ``token_source="estimated"``.

    The graph brings its own tools. To benchmark it in a sandbox, bind the
    sandbox's ``get_tools()`` into the graph.
    """

    adapter_type = "langgraph"

    def __init__(
        self,
        agent_id: str,
        graph: Any,
        *,
        role_description: str = "",
        system_prompt: str | None = None,
        model: str = "langgraph",
        tracer: Tracer | None = None,
    ) -> None:
        if not isinstance(graph, AsyncGraph | SyncGraph):
            raise TypeError("graph must provide ainvoke(state) or invoke(state)")
        super().__init__(
            agent_id,
            role_description=role_description,
            tracer=tracer or trace.get_tracer(TRACER_NAME),
        )
        self.graph = graph
        self.system_prompt = system_prompt
        self.model = model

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
            inputs: list[dict[str, str]] = []
            if self.system_prompt:
                inputs.append({"role": "system", "content": self.system_prompt})
            inputs.append({"role": "user", "content": message})

            start = time.perf_counter()
            state = await self._invoke({"messages": inputs}, run_id)
            latency_ms = (time.perf_counter() - start) * 1000

            messages = list(_field(state, "messages", None) or []) if state is not None else []
            if not messages:
                raise ValueError(f"graph for {self.agent_id} returned no messages: {state!r}")
            produced = _produced_after(messages, message)
            content = message_text(messages[-1])

            usages = [u for u in (message_usage(m) for m in produced if _is_ai(m)) if u]
            if usages:
                prompt_tokens = sum(u[0] for u in usages)
                completion_tokens = sum(u[1] for u in usages)
                token_source = "reported"
            else:
                prompt_tokens = sum(estimate_tokens(m["content"]) for m in inputs)
                completion_tokens = estimate_tokens(content)
                token_source = "estimated"
            model = next((n for n in map(_model_name, reversed(produced)) if n), self.model)

            span.set_attributes(
                {
                    "model": model,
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
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
                trace_id=format(ctx.trace_id, "032x") if ctx.is_valid else None,
                span_id=format(ctx.span_id, "016x") if ctx.is_valid else None,
            )

    async def _invoke(self, state: dict[str, Any], run_id: str) -> Any:
        if isinstance(self.graph, AsyncGraph):
            method, is_async = self.graph.ainvoke, True
        else:
            method, is_async = self.graph.invoke, False
        kwargs = {}
        if _accepts_config(method):
            # Checkpointed graphs need a thread id; one per run keeps runs separate.
            kwargs["config"] = {"configurable": {"thread_id": f"{run_id}:{self.agent_id}"}}
        if is_async:
            return await method(state, **kwargs)
        return await asyncio.to_thread(method, state, **kwargs)


class FakeCompiledGraph:
    """Minimal LangGraph-shaped graph for tests and demos (no langgraph needed).

    Appends one AI message per call. ``reply`` maps the incoming messages to
    the reply text; ``usage`` (input, output) is attached as LangChain-style
    ``usage_metadata`` when given, otherwise the reply reports no usage.
    """

    def __init__(
        self,
        reply: Any = None,
        *,
        usage: tuple[int, int] | None = None,
        model: str | None = None,
    ) -> None:
        self.reply = reply or (lambda messages: f"graph saw: {message_text(messages[-1])}")
        self.usage = usage
        self.model = model
        self.calls: list[dict[str, Any]] = []

    async def ainvoke(self, input: dict[str, Any], config: dict[str, Any] | None = None) -> Any:
        self.calls.append({"input": input, "config": config})
        await asyncio.sleep(0)
        message: dict[str, Any] = {"type": "ai", "content": self.reply(input["messages"])}
        if self.usage:
            message["usage_metadata"] = {
                "input_tokens": self.usage[0],
                "output_tokens": self.usage[1],
                "total_tokens": sum(self.usage),
            }
        if self.model:
            message["response_metadata"] = {"model_name": self.model}
        return {"messages": [*input["messages"], message]}


def _produced_after(messages: list[Any], user_text: str) -> list[Any]:
    """Messages the graph added after this call's user message.

    The returned state may carry earlier turns (checkpointed threads), so
    find the last matching user message instead of slicing by input length.
    """
    for index in range(len(messages) - 1, -1, -1):
        kind = _field(messages[index], "type") or _field(messages[index], "role")
        if kind in ("human", "user") and message_text(messages[index]) == user_text:
            return messages[index + 1 :] or messages[-1:]
    return messages[-1:]


def _accepts_config(method: Any) -> bool:
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False
    return "config" in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


def _preview(text: str) -> str:
    return text if len(text) <= PREVIEW_CHARS else text[: PREVIEW_CHARS - 3] + "..."
