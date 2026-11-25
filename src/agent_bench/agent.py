"""Generic swarm agent and the factory that builds agents from a FrameworkConfig."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, Tracer, TracerProvider
from pydantic import BaseModel, Field

from agent_bench.config import AgentProfile, FrameworkConfig
from agent_bench.llm import BaseLLMProvider, ChatMessage, create_llm_provider
from agent_bench.skills import SkillRegistry

PREVIEW_CHARS = 256
TRACER_NAME = "agent_bench"

Tool = Callable[..., Any]


def _preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


class AgentMessage(BaseModel):
    message_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    run_id: str
    sender_id: str
    recipient_id: str
    content: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    trace_id: str | None = None
    span_id: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class TokenBudgetExceeded(RuntimeError):
    pass


class TokenBudget:
    """Session-wide token ledger shared by all agents from one factory build.

    The check happens before each LLM call and usage is recorded after it, so
    concurrent agents can overshoot the limit by at most one call each.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    @property
    def remaining(self) -> int:
        return max(self.limit - self.used, 0)

    def check(self) -> None:
        if self.used >= self.limit:
            raise TokenBudgetExceeded(
                f"Session token budget exhausted: used {self.used} of {self.limit}"
            )

    def consume(self, tokens: int) -> None:
        self.used += tokens


class SwarmAgent:
    def __init__(
        self,
        profile: AgentProfile,
        llm_provider: BaseLLMProvider,
        *,
        system_prompt: str | None = None,
        tools: Mapping[str, Tool] | None = None,
        tracer: Tracer | None = None,
        token_budget: TokenBudget | None = None,
    ) -> None:
        self.agent_id = profile.agent_id
        self.profile = profile
        self.llm_provider = llm_provider
        self.system_prompt = system_prompt if system_prompt is not None else profile.role_persona
        self.tools: dict[str, Tool] = dict(tools or {})
        self.tracer = tracer or trace.get_tracer(TRACER_NAME)
        self.token_budget = token_budget

    def __repr__(self) -> str:
        return f"SwarmAgent(agent_id={self.agent_id!r}, model={self.llm_provider.model!r})"

    async def act(
        self, message: str, sender_id: str = "SYSTEM", run_id: str = "default"
    ) -> AgentMessage:
        # start_as_current_span records any exception and marks the span ERROR,
        # so failed calls still land in telemetry.
        with self.tracer.start_as_current_span("agent.act") as span:
            span.set_attributes(
                {
                    "run_id": run_id,
                    "agent_id": self.agent_id,
                    "sender_id": sender_id,
                    "model": self.llm_provider.model,
                    "input_preview": _preview(message),
                }
            )
            if self.token_budget is not None:
                self.token_budget.check()

            params = self.profile.execution_parameters
            response = await self.llm_provider.generate(
                [
                    ChatMessage(role="system", content=self.system_prompt),
                    ChatMessage(role="user", content=message),
                ],
                temperature=params.temperature,
                max_output_tokens=params.max_output_tokens,
            )
            if self.token_budget is not None:
                self.token_budget.consume(response.total_tokens)

            span.set_attributes(
                {
                    "model": response.model,
                    "prompt_tokens": response.prompt_tokens,
                    "completion_tokens": response.completion_tokens,
                    "latency_ms": response.latency_ms,
                    "output_preview": _preview(response.content),
                }
            )
            span.set_status(Status(StatusCode.OK))

            ctx = span.get_span_context()
            return AgentMessage(
                run_id=run_id,
                sender_id=self.agent_id,
                recipient_id=sender_id,
                content=response.content,
                model=response.model,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
                latency_ms=response.latency_ms,
                trace_id=format(ctx.trace_id, "032x") if ctx.is_valid else None,
                span_id=format(ctx.span_id, "016x") if ctx.is_valid else None,
            )


class AgentFactory:
    """Builds every agent in ``config.agent_swarm_factory``.

    All agents share one LLM provider (created from ``base_compute_layer``
    unless one is injected) and one TokenBudget per ``build()`` call.
    """

    def __init__(
        self,
        config: FrameworkConfig,
        skill_registry: SkillRegistry,
        tool_registry: Mapping[str, Tool] | None = None,
        *,
        llm_provider: BaseLLMProvider | None = None,
        tracer_provider: TracerProvider | None = None,
    ) -> None:
        self.config = config
        self.skill_registry = skill_registry
        self.tool_registry: dict[str, Tool] = dict(tool_registry or {})
        self.llm_provider = llm_provider or create_llm_provider(config.base_compute_layer)
        self.tracer_provider = tracer_provider

    def _resolve_tools(self, profile: AgentProfile) -> dict[str, Tool]:
        missing = [name for name in profile.assigned_tools if name not in self.tool_registry]
        if missing:
            raise ValueError(
                f"Agent '{profile.agent_id}' requests unregistered tool(s) {missing}; "
                f"registered tools: {sorted(self.tool_registry) or 'none'}"
            )
        return {name: self.tool_registry[name] for name in profile.assigned_tools}

    def build_agent(
        self, profile: AgentProfile, *, token_budget: TokenBudget | None = None
    ) -> SwarmAgent:
        provider = self.tracer_provider or trace.get_tracer_provider()
        return SwarmAgent(
            profile,
            self.llm_provider,
            system_prompt=self.skill_registry.build_system_prompt(
                profile.role_persona, profile.assigned_skills
            ),
            tools=self._resolve_tools(profile),
            tracer=provider.get_tracer(TRACER_NAME),
            token_budget=token_budget,
        )

    def build(self) -> dict[str, SwarmAgent]:
        budget = TokenBudget(self.config.base_compute_layer.max_token_budget_per_session)
        return {
            profile.agent_id: self.build_agent(profile, token_budget=budget)
            for profile in self.config.agent_swarm_factory
        }
