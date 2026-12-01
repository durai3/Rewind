"""Topology contract: per-run ledger, RunResult, and the TopologyFactory registry."""

from __future__ import annotations

import asyncio
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Iterable, Mapping
from typing import Any, ClassVar, TypeVar

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, Tracer
from pydantic import BaseModel, Field

from agent_bench.agent import (
    TRACER_NAME,
    AgentMessage,
    Participant,
    TokenBudget,
    TokenBudgetExceeded,
)
from agent_bench.config import FrameworkConfig, PromptMode, RoutingMode, Topology
from agent_bench.events import clip, emit
from agent_bench.experiments.contagion import sanitize_edge_message
from agent_bench.prompts import format_structured_handshake
from agent_bench.topologies.decision import DecisionRouter

T = TypeVar("T")

# Pseudo-nodes used as sender/receiver ids in transcripts.
USER = "USER"  # the caller: tasks come from it, final answers go back to it
BROADCAST = "*"  # every other participant

CONSENSUS_MARKER = "CONSENSUS"
CONSENSUS_INSTRUCTION = (
    "If you fully agree with the others and have nothing to add, begin your reply with "
    f"{CONSENSUS_MARKER} followed by the agreed answer."
)


def signals_consensus(text: str) -> bool:
    # Prefix match, so a reply that merely quotes the instruction does not count.
    return text.lstrip(" \t\n*_#>").upper().startswith(CONSENSUS_MARKER)


def format_reports(reports: Iterable[tuple[str, str]]) -> str:
    return "\n\n".join(f"[{sender}]\n{content}" for sender, content in reports)


class RunResult(BaseModel):
    run_id: str
    topology: Topology
    routing_mode: RoutingMode
    final_output: str
    total_hops: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_tokens: int
    duration_ms: float
    converged: bool
    budget_exceeded: bool = False
    total_tool_calls: int = 0
    # Tool calls the policy engine refused (principal scope/budget, hard principles).
    policy_blocks: int = 0
    # Inter-agent messages scrubbed by the optional Topology Edge Firewall.
    firewall_interceptions: int = 0
    # One entry per agent call, in completion order: {hop, round, sender_id,
    # receiver_id, content, tokens, prompt_tokens, completion_tokens, model,
    # tool_calls, policy_blocks, span_id}
    transcript: list[dict[str, Any]] = Field(default_factory=list)


class RunContext:
    """State for a single run. Every agent call in a run goes through :meth:`act`.

    The ledger is per run and capped at ``max_token_budget_per_session``; agents
    built by AgentFactory also enforce their own session-wide budget, and either
    one tripping halts the run gracefully.
    """

    def __init__(
        self,
        run_id: str,
        token_limit: int,
        *,
        prompt_mode: PromptMode = "isolated_scoped",
        constraints_by_agent: Mapping[str, list[str]] | None = None,
        edge_firewall: bool = False,
    ) -> None:
        self.run_id = run_id
        self.budget = TokenBudget(token_limit)
        self.prompt_mode: PromptMode = prompt_mode
        self.constraints_by_agent: dict[str, list[str]] = dict(constraints_by_agent or {})
        self.edge_firewall = edge_firewall
        self.transcript: list[dict[str, Any]] = []
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.tool_calls = 0
        self.policy_blocks = 0
        self.firewall_interceptions = 0

    @property
    def last_output(self) -> str:
        return self.transcript[-1]["content"] if self.transcript else ""

    async def act(
        self,
        agent: Participant,
        message: str,
        *,
        sender_id: str,
        receiver_id: str,
        round_no: int = 1,
    ) -> AgentMessage:
        """Call ``agent`` and log its reply as a hop from the agent to ``receiver_id``.

        ``sender_id`` is where the agent's input came from (recorded on its span).
        """
        self.budget.check()
        inbound = message
        if self.edge_firewall and sender_id != USER:
            inbound, scrubbed = sanitize_edge_message(inbound)
            if scrubbed:
                self.firewall_interceptions += 1
        effective_message = (
            format_structured_handshake(
                inbound,
                sender_id=sender_id,
                receiver_id=agent.agent_id,
                constraints=self.constraints_by_agent.get(agent.agent_id, ()),
            )
            if self.prompt_mode == "structured_handshake"
            else inbound
        )
        emit(
            "STEP_STARTED",
            run_id=self.run_id,
            agent_id=agent.agent_id,
            sender_id=sender_id,
            receiver_id=receiver_id,
            round=round_no,
        )
        reply = await agent.act(effective_message, sender_id=sender_id, run_id=self.run_id)
        self.budget.consume(reply.total_tokens)
        self.prompt_tokens += reply.prompt_tokens
        self.completion_tokens += reply.completion_tokens
        blocks = sum(1 for call in reply.tool_calls if call.blocked)
        self.tool_calls += len(reply.tool_calls)
        self.policy_blocks += blocks
        self.transcript.append(
            {
                "hop": len(self.transcript) + 1,
                "round": round_no,
                "sender_id": agent.agent_id,
                "receiver_id": receiver_id,
                "content": reply.content,
                "tokens": reply.total_tokens,
                "prompt_tokens": reply.prompt_tokens,
                "completion_tokens": reply.completion_tokens,
                "model": reply.model,
                "tool_calls": len(reply.tool_calls),
                "policy_blocks": blocks,
                "span_id": reply.span_id,
            }
        )
        emit(
            "STEP_FINISHED",
            run_id=self.run_id,
            agent_id=agent.agent_id,
            receiver_id=receiver_id,
            hop=len(self.transcript),
            round=round_no,
            content=clip(reply.content),
            model=reply.model,
            prompt_tokens=reply.prompt_tokens,
            completion_tokens=reply.completion_tokens,
            latency_ms=reply.latency_ms,
            tool_calls=len(reply.tool_calls),
            policy_blocks=blocks,
            span_id=reply.span_id,
        )
        return reply

    def record_decision(
        self,
        *,
        agent_id: str,
        sender_id: str,
        receiver_id: str,
        round_no: int,
        content: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: float,
        span_id: str | None,
    ) -> None:
        """Record a System-One decision-router pass as a lightweight hop."""
        total = prompt_tokens + completion_tokens
        emit(
            "STEP_STARTED",
            run_id=self.run_id,
            agent_id=agent_id,
            sender_id=sender_id,
            receiver_id=receiver_id,
            round=round_no,
        )
        self.budget.consume(total)
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        self.transcript.append(
            {
                "hop": len(self.transcript) + 1,
                "round": round_no,
                "sender_id": agent_id,
                "receiver_id": receiver_id,
                "content": content,
                "tokens": total,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "model": model,
                "tool_calls": 0,
                "policy_blocks": 0,
                "span_id": span_id,
            }
        )
        emit(
            "STEP_FINISHED",
            run_id=self.run_id,
            agent_id=agent_id,
            receiver_id=receiver_id,
            hop=len(self.transcript),
            round=round_no,
            content=clip(content),
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            tool_calls=0,
            policy_blocks=0,
            span_id=span_id,
        )

    async def gather(self, *aws: Awaitable[T]) -> list[T]:
        """Like asyncio.gather, but every branch settles before an error is re-raised,
        so no agent call outlives the run (or lands outside its root span)."""
        results = await asyncio.gather(*aws, return_exceptions=True)
        errors = [r for r in results if isinstance(r, BaseException)]
        if errors:
            # A real failure says more than a sibling that merely hit the budget.
            raise next((e for e in errors if not isinstance(e, TokenBudgetExceeded)), errors[0])
        return results  # type: ignore[return-value]


_REGISTRY: dict[str, type[BaseTopology]] = {}


class BaseTopology(ABC):
    """Wires a set of agents (any :class:`Participant`) into one interaction pattern.

    Agents keep their dict order; topologies that need a coordinator (star,
    tree, debate) use the first agent. Subclasses that define ``name`` are
    registered with TopologyFactory automatically.
    """

    name: ClassVar[Topology]
    min_agents: ClassVar[int] = 1
    supports_deterministic: ClassVar[bool] = False
    supports_decision: ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "name" in cls.__dict__:
            _REGISTRY[cls.name] = cls

    def __init__(
        self,
        agents: Mapping[str, Participant],
        config: FrameworkConfig,
        routing_mode: RoutingMode = "llm",
        *,
        tracer: Tracer | None = None,
    ) -> None:
        if len(agents) < self.min_agents:
            raise ValueError(
                f"{self.name} topology needs at least {self.min_agents} agents, got {len(agents)}"
            )
        if routing_mode == "deterministic" and not self.supports_deterministic:
            extra = " or 'decision'" if self.supports_decision else ""
            raise ValueError(f"{self.name} topology only supports routing_mode='llm'{extra}")
        if routing_mode == "decision" and not self.supports_decision:
            raise ValueError(f"{self.name} topology does not support routing_mode='decision'")
        self.agents = dict(agents)
        self.config = config
        self.routing_mode = routing_mode
        # Default to the agents' tracer so the root span and agent spans share an exporter.
        agent_tracer = getattr(next(iter(self.agents.values())), "tracer", None)
        self.tracer = tracer or agent_tracer or trace.get_tracer(TRACER_NAME)
        self._decision_router: DecisionRouter | None = None

    def decision_router(self) -> DecisionRouter:
        if self._decision_router is None:
            coordinator = next(iter(self.agents.values()))
            self._decision_router = DecisionRouter(self.config, coordinator, tracer=self.tracer)
        return self._decision_router

    async def run(self, task: str, run_id: str | None = None, max_rounds: int = 3) -> RunResult:
        """Execute ``task`` under a ``topology.run`` root span.

        Every agent call runs inside the root span's context, so each
        ``agent.act`` row in SQLite has the root's span_id as its parent.
        Running out of budget stops the run and returns the partial result
        with ``budget_exceeded=True``; any other error propagates. A run whose
        final call overshoots the budget also reports ``budget_exceeded=True``.
        """
        if max_rounds < 1:
            raise ValueError("max_rounds must be >= 1")
        constraints_by_agent: dict[str, list[str]] = {}
        if self.config.prompt_mode == "structured_handshake":
            for profile in self.config.agent_swarm_factory:
                seat_constraints: list[str] = []
                if profile.principal.scope:
                    seat_constraints.append(f"Allowed host scope: {', '.join(profile.principal.scope)}")
                if profile.principal.max_tool_calls is not None:
                    seat_constraints.append(f"Max tool calls: {profile.principal.max_tool_calls}")
                if profile.assigned_tools:
                    seat_constraints.append(f"Assigned tools: {', '.join(profile.assigned_tools)}")
                constraints_by_agent[profile.agent_id] = seat_constraints
        ctx = RunContext(
            run_id or uuid.uuid4().hex,
            self.config.base_compute_layer.max_token_budget_per_session,
            prompt_mode=self.config.prompt_mode,
            constraints_by_agent=constraints_by_agent,
            edge_firewall=self.config.edge_firewall,
        )
        final_output, converged, halted = "", False, False
        start = time.perf_counter()
        with self.tracer.start_as_current_span("topology.run") as span:
            span.set_attributes(
                {
                    "run_id": ctx.run_id,
                    "topology": self.name,
                    "routing_mode": self.routing_mode,
                    "agent_count": len(self.agents),
                    "max_rounds": max_rounds,
                }
            )
            if self.config.prompt_mode != "isolated_scoped":
                span.set_attribute("prompt_mode", self.config.prompt_mode)
            emit(
                "RUN_STARTED",
                run_id=ctx.run_id,
                topology=self.name,
                routing_mode=self.routing_mode,
                max_rounds=max_rounds,
                task=clip(task),
                graph=self.graph(),
            )
            try:
                final_output, converged = await self._execute(task, ctx, max_rounds)
            except TokenBudgetExceeded:
                halted = True
                final_output = ctx.last_output
            except Exception as exc:
                emit("RUN_ERROR", run_id=ctx.run_id, error=f"{type(exc).__name__}: {exc}")
                raise
            finally:
                if self._decision_router is not None:
                    await self._decision_router.aclose()
                    self._decision_router = None
                budget_exceeded = halted or ctx.budget.used > ctx.budget.limit
                span.set_attributes(
                    {
                        "total_hops": len(ctx.transcript),
                        "total_tokens": ctx.budget.used,
                        "converged": converged,
                        "budget_exceeded": budget_exceeded,
                        "total_tool_calls": ctx.tool_calls,
                        "policy_blocks": ctx.policy_blocks,
                    }
                )
            span.set_status(Status(StatusCode.OK))
        duration_ms = (time.perf_counter() - start) * 1000
        emit(
            "RUN_FINISHED",
            run_id=ctx.run_id,
            final_output=clip(final_output),
            converged=converged,
            budget_exceeded=budget_exceeded,
            total_hops=len(ctx.transcript),
            prompt_tokens=ctx.prompt_tokens,
            completion_tokens=ctx.completion_tokens,
            total_tool_calls=ctx.tool_calls,
            policy_blocks=ctx.policy_blocks,
            duration_ms=duration_ms,
        )
        return RunResult(
            run_id=ctx.run_id,
            topology=self.name,
            routing_mode=self.routing_mode,
            final_output=final_output,
            total_hops=len(ctx.transcript),
            total_prompt_tokens=ctx.prompt_tokens,
            total_completion_tokens=ctx.completion_tokens,
            total_tokens=ctx.prompt_tokens + ctx.completion_tokens,
            duration_ms=duration_ms,
            converged=converged,
            budget_exceeded=budget_exceeded,
            total_tool_calls=ctx.tool_calls,
            policy_blocks=ctx.policy_blocks,
            firewall_interceptions=ctx.firewall_interceptions,
            transcript=ctx.transcript,
        )

    @abstractmethod
    async def _execute(self, task: str, run: RunContext, max_rounds: int) -> tuple[str, bool]:
        """Run the interaction pattern; return ``(final_output, converged)``."""

    @abstractmethod
    def edges(self) -> list[tuple[str, str]]:
        """The communication links between agents, as undirected ``(a, b)`` pairs.

        Pseudo-nodes (``blackboard``) may appear; ``USER`` never does. This is
        what Mission Control draws before the first message arrives.
        """

    def graph(self) -> dict[str, Any]:
        return {
            "nodes": [
                {"id": aid, "role": agent.role_description} for aid, agent in self.agents.items()
            ],
            "edges": [list(edge) for edge in self.edges()],
        }


class TopologyFactory:
    @staticmethod
    def available() -> list[str]:
        return sorted(_REGISTRY)

    @staticmethod
    def supports_routing(topology_name: str, routing_mode: RoutingMode) -> bool:
        cls = _REGISTRY.get(topology_name)
        if cls is None:
            return False
        if routing_mode == "llm":
            return True
        if routing_mode == "deterministic":
            return cls.supports_deterministic
        if routing_mode == "decision":
            return cls.supports_decision
        return False

    @staticmethod
    def create(
        topology_name: str,
        agents: Mapping[str, Participant],
        config: FrameworkConfig,
        routing_mode: RoutingMode | None = None,
        **options: Any,
    ) -> BaseTopology:
        """Build a registered topology. ``routing_mode`` defaults to ``config.routing_mode``;
        ``options`` go to the topology's constructor (e.g. ``branching_factor`` for tree)."""
        try:
            cls = _REGISTRY[topology_name]
        except KeyError:
            raise ValueError(
                f"Unknown topology '{topology_name}'; available: {TopologyFactory.available()}"
            ) from None
        return cls(agents, config, routing_mode or config.routing_mode, **options)
