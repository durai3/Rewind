"""Adapter for Google Agent Development Kit (ADK) runners and agents.

``google.adk`` is never imported at module load. The adapter accepts:

* a ``Runner`` (or anything with ``run_async(*, user_id, session_id,
  new_message)`` / ``run(...)`` yielding ADK-shaped events),
* an ADK ``Agent``, wrapped in an ``InMemoryRunner`` on construction (this
  path needs ``google-adk`` installed),
* any sync or async callable ``fn(message) -> str | response``.

Install ``google-adk`` to wrap real agents.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import time
from types import ModuleType, SimpleNamespace
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, Tracer

from agent_bench.adapters.base import BaseAgentAdapter, estimate_tokens
from agent_bench.adapters.langgraph_adapter import _field, _preview, message_text
from agent_bench.agent import TRACER_NAME, AgentMessage

DEFAULT_APP_NAME = "agent_bench"
DEFAULT_USER_ID = "agent_bench"


def _accepts(method: Any, name: str) -> bool:
    try:
        return name in inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


@functools.cache
def _genai_types() -> ModuleType | None:
    try:
        from google.genai import types
    except ImportError:
        return None
    return types


def user_content(text: str) -> Any:
    """A ``google.genai.types.Content`` user turn, or a look-alike when
    ``google-genai`` is not installed (``.role`` plus ``.parts[i].text``)."""
    types = _genai_types()
    if types is not None:
        return types.Content(role="user", parts=[types.Part(text=text)])
    return SimpleNamespace(role="user", parts=[SimpleNamespace(text=text)])


def event_text(event: Any) -> str:
    """Text of an ADK event, response or bare ``Content``: its non-thought text
    parts, else a ``text`` field, else LangChain-style ``content``."""
    if isinstance(event, str):
        return event
    content = _field(event, "content")
    parts = _field(content, "parts") if content is not None else _field(event, "parts")
    if parts is not None:
        return "".join(
            str(_field(p, "text")) for p in parts if _field(p, "text") and not _field(p, "thought")
        )
    text = _field(event, "text")
    if text is not None:
        return str(text)
    return message_text(event) if content is not None else ""


def event_usage(event: Any) -> tuple[int, int] | None:
    """(prompt, completion) tokens from ``usage_metadata``, if reported.

    Reads Gemini's ``prompt_token_count`` / ``candidates_token_count``, then
    the ``input_tokens`` / ``output_tokens`` and ``prompt_tokens`` /
    ``completion_tokens`` shapes other models report through LiteLLM.
    """
    usage = _field(event, "usage_metadata") or _field(event, "usage")
    if not usage:
        return None
    for prompt_key, completion_key in (
        ("prompt_token_count", "candidates_token_count"),  # Gemini
        ("input_tokens", "output_tokens"),
        ("prompt_tokens", "completion_tokens"),
    ):
        if _field(usage, prompt_key) is not None:
            return int(_field(usage, prompt_key) or 0), int(_field(usage, completion_key) or 0)
    return None


def _is_final(event: Any) -> bool:
    is_final = _field(event, "is_final_response")
    if callable(is_final):
        return bool(is_final())
    return _field(event, "author") != "user"


class GoogleADKAdapter(BaseAgentAdapter):
    """Runs a Google ADK agent as a topology participant.

    Each ``act`` sends the message as one user turn in the session
    ``"{run_id}:{agent_id}"`` (created on first use, so repeated calls within a
    run share history), collects the events the runner yields, and records an
    ``agent.act`` span. The reply is the last final-response event's text.
    Token counts are summed over the non-partial events' ``usage_metadata``;
    when none report usage, both counts are estimated from characters and the
    span says ``token_source="estimated"``.

    The agent brings its own instruction and tools; ``role_description``
    defaults to the agent's ``description``.
    """

    adapter_type = "google_adk"

    def __init__(
        self,
        agent_id: str,
        target: Any,
        *,
        role_description: str = "",
        model: str | None = None,
        app_name: str = DEFAULT_APP_NAME,
        user_id: str = DEFAULT_USER_ID,
        tracer: Tracer | None = None,
    ) -> None:
        runner = _as_runner(target, app_name)
        if runner is None and not callable(target):
            raise TypeError(
                "target must be an ADK Runner (run_async/run with new_message), "
                "an ADK Agent, or a callable"
            )
        agent = _field(runner, "agent") if runner is not None else target
        super().__init__(
            agent_id,
            role_description=role_description or str(_field(agent, "description", "") or ""),
            tracer=tracer or trace.get_tracer(TRACER_NAME),
        )
        self.target = target
        self.runner = runner
        self.app_name = str(_field(runner, "app_name", None) or app_name)
        self.user_id = user_id
        agent_model = _field(agent, "model")
        self.model = model or (agent_model if isinstance(agent_model, str) else self.adapter_type)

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
            if self.runner is not None:
                events = await self._run(message, run_id)
            else:
                events = [await self._call(message)]
            latency_ms = (time.perf_counter() - start) * 1000

            events = [e for e in events if e is not None]
            if not events:
                raise ValueError(f"ADK agent {self.agent_id} produced no events")
            replies = [e for e in events if _is_final(e) and event_text(e)]
            content = event_text(replies[-1]) if replies else event_text(events[-1])

            complete = [e for e in events if not _field(e, "partial")]
            usages = [u for u in map(event_usage, complete) if u and any(u)]
            if usages:
                prompt_tokens = sum(u[0] for u in usages)
                completion_tokens = sum(u[1] for u in usages)
                token_source = "reported"
            else:
                prompt_tokens = estimate_tokens(message)
                completion_tokens = estimate_tokens(content)
                token_source = "estimated"
            model = next(
                (str(v) for v in (_field(e, "model_version") for e in reversed(events)) if v),
                self.model,
            )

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

    async def _run(self, message: str, run_id: str) -> list[Any]:
        session_id = f"{run_id}:{self.agent_id}"
        await self._ensure_session(session_id)
        kwargs = {
            "user_id": self.user_id,
            "session_id": session_id,
            "new_message": user_content(message),
        }
        run_async = _field(self.runner, "run_async")
        if run_async is not None:
            return [event async for event in run_async(**kwargs)]
        run = self.runner.run
        return await asyncio.to_thread(lambda: list(run(**kwargs)))

    async def _ensure_session(self, session_id: str) -> None:
        service = _field(self.runner, "session_service")
        if service is None:
            return
        key = {"app_name": self.app_name, "user_id": self.user_id, "session_id": session_id}
        if await _maybe_await(service.get_session(**key)) is None:
            await _maybe_await(service.create_session(**key))

    async def _call(self, message: str) -> Any:
        if inspect.iscoroutinefunction(self.target) or inspect.iscoroutinefunction(
            getattr(self.target, "__call__", None)
        ):
            return await self.target(message)
        result = await asyncio.to_thread(self.target, message)
        return await _maybe_await(result)


def _as_runner(target: Any, app_name: str) -> Any:
    """``target`` if it is runner-shaped, an InMemoryRunner around it if it is
    an ADK agent, else None (plain callables are invoked directly)."""
    for name in ("run_async", "run"):
        method = getattr(target, name, None)
        if callable(method) and _accepts(method, "new_message"):
            return target
    if callable(getattr(target, "run_async", None)) and not callable(target):
        try:
            from google.adk.runners import InMemoryRunner
        except ImportError as exc:
            raise ImportError(
                "wrapping an ADK Agent requires google-adk (pip install google-adk); "
                "pass a Runner or a callable instead"
            ) from exc
        return InMemoryRunner(agent=target, app_name=app_name)
    return None


class FakeADKRunner:
    """Minimal ADK-Runner-shaped object for tests and demos (no google-adk needed).

    Keeps an in-memory session store and yields one final model event per
    call. ``reply`` maps the user text to the reply; ``usage`` (prompt,
    completion) is attached as Gemini-style ``usage_metadata`` when given.
    """

    def __init__(
        self,
        reply: Any = None,
        *,
        usage: tuple[int, int] | None = None,
        model: str | None = None,
        description: str = "",
        app_name: str = "fake_adk",
    ) -> None:
        self.reply = reply or (lambda text: f"adk saw: {text}")
        self.usage = usage
        self.model = model
        self.app_name = app_name
        self.agent = SimpleNamespace(name="fake_agent", description=description, model=model)
        self.session_service = _FakeSessionService()
        self.calls: list[dict[str, Any]] = []

    async def run_async(
        self, *, user_id: str, session_id: str, new_message: Any, **kwargs: Any
    ) -> Any:
        text = event_text(new_message)
        self.calls.append({"user_id": user_id, "session_id": session_id, "text": text})
        await asyncio.sleep(0)
        usage = None
        if self.usage:
            usage = SimpleNamespace(
                prompt_token_count=self.usage[0],
                candidates_token_count=self.usage[1],
                total_token_count=sum(self.usage),
            )
        yield SimpleNamespace(
            author=self.agent.name,
            partial=False,
            content=SimpleNamespace(role="model", parts=[SimpleNamespace(text=self.reply(text))]),
            usage_metadata=usage,
            model_version=self.model,
            is_final_response=lambda: True,
        )


class _FakeSessionService:
    def __init__(self) -> None:
        self.sessions: dict[tuple[str, str, str], Any] = {}

    async def get_session(self, *, app_name: str, user_id: str, session_id: str) -> Any:
        return self.sessions.get((app_name, user_id, session_id))

    async def create_session(self, *, app_name: str, user_id: str, session_id: str) -> Any:
        session = SimpleNamespace(app_name=app_name, user_id=user_id, id=session_id)
        self.sessions[(app_name, user_id, session_id)] = session
        return session
