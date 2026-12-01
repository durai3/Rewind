"""Pydantic v2 schemas for runtime JSON benchmark profiles."""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path
from typing import Literal, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

Topology = Literal["star", "mesh", "tree", "chain", "blackboard", "debate"]
ProviderName = Literal["mock", "ollama", "openai", "gemini"]
DEFAULT_OLLAMA_URL = "http://localhost:11434"
RoutingMode = Literal["llm", "deterministic", "decision"]
# eager: full skill bodies in every prompt; progressive: names + descriptions,
# bodies fetched on demand with the load_skill tool (see agent_bench.skills).
SkillMode = Literal["eager", "progressive"]
# isolated_scoped: each seat sees only its own persona, skills and tools;
# shared_monolithic: every seat sees the full team master prompt + an active role tag;
# structured_handshake: scoped persona + strict GOAL/CONSTRAINTS/OUTPUT_SCHEMA handoffs.
PromptMode = Literal["isolated_scoped", "shared_monolithic", "structured_handshake"]
# How agents call tools: "native" uses the provider's function-calling API,
# "text" the TOOL_CALL line protocol, "auto" native whenever the provider
# supports it (see agent_bench.agent.resolve_tool_calling).
ToolCallingMode = Literal["auto", "native", "text"]
# Overrides the "auto" default for configs that do not set tool_calling, so a
# run built in code (missions, sweeps) can be switched without editing it.
TOOL_CALLING_ENV = "REWIND_TOOL_CALLING"


def default_tool_calling() -> ToolCallingMode:
    """``$REWIND_TOOL_CALLING`` when set, else ``"auto"``; a bad value fails loudly."""
    value = os.environ.get(TOOL_CALLING_ENV, "").strip().lower() or "auto"
    if value not in get_args(ToolCallingMode):
        raise ValueError(
            f"${TOOL_CALLING_ENV}={value!r} is not one of {list(get_args(ToolCallingMode))}"
        )
    return cast(ToolCallingMode, value)


class _ConfigModel(BaseModel):
    # Unknown keys are rejected so a typo in a profile fails loudly instead of
    # silently running a benchmark with defaults.
    model_config = ConfigDict(extra="forbid", frozen=True)


class ComputeConfig(_ConfigModel):
    """Which model serves the swarm, and where.

    ``base_url`` is the Ollama server for ``provider="ollama"``. The cloud
    providers use it only when it is set to something other than the Ollama
    default (e.g. a vLLM, Groq or OpenRouter endpoint for ``"openai"``);
    otherwise they use ``OPENAI_BASE_URL`` / their public endpoint. API keys are
    never stored in the profile: ``api_key_env`` names the environment variable
    holding one (default ``OPENAI_API_KEY`` or ``GEMINI_API_KEY``).
    """

    primary_model: str = Field(min_length=1)
    fallback_model: str | None = None
    provider: ProviderName = "mock"
    base_url: str = DEFAULT_OLLAMA_URL
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    # Ollama thinking models (qwen3, deepseek-r1) reason in a hidden channel that
    # counts against max_output_tokens and can leave the reply empty; false asks
    # them to answer directly. Set true to benchmark with reasoning on.
    think: bool = False
    # A profile's explicit value always wins over $REWIND_TOOL_CALLING.
    tool_calling: ToolCallingMode = Field(default_factory=default_tool_calling)
    max_token_budget_per_session: int = Field(default=500_000, gt=0)


class SeatCompute(_ConfigModel):
    """A per-agent model override: the seat-level model mix.

    Unset fields inherit ``base_compute_layer``. Switching ``provider`` drops
    the base's provider-specific fields (``base_url``, ``api_key_env``,
    ``fallback_model``) unless this override sets them, so a Gemini seat in an
    Ollama team never inherits the Ollama URL.
    """

    provider: ProviderName | None = None
    primary_model: str | None = Field(default=None, min_length=1)
    fallback_model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    think: bool | None = None
    tool_calling: ToolCallingMode | None = None

    def resolve(self, base: ComputeConfig) -> ComputeConfig:
        fields = base.model_dump()
        if self.provider is not None and self.provider != base.provider:
            fields.update(base_url=DEFAULT_OLLAMA_URL, api_key_env=None, fallback_model=None)
        fields.update(self.model_dump(exclude_none=True))
        return ComputeConfig(**fields)


class AgentExecutionParams(_ConfigModel):
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_output_tokens: int = Field(default=1024, gt=0)


class PrincipalConfig(_ConfigModel):
    """The agent as a security principal: who it is and what its tools may reach.

    ``assigned_tools`` already limits *which* tools an agent holds; the
    principal limits *how* it may use them, and the policy engine enforces it
    on every call (see ``agent_bench.policy``).
    """

    # Stable identity for audit logs; defaults to rewind://agents/<agent_id>.
    identity: str | None = None
    # Host globs (e.g. "*.acme.rewind.internal") that host-like tool arguments
    # must match; empty means the principal adds no network restriction.
    scope: list[str] = Field(default_factory=list)
    # Authorised tool calls allowed per run; None means unlimited.
    max_tool_calls: int | None = Field(default=None, gt=0)
    # Per-agent token budget per run; None means bounded only by session budget.
    max_tokens: int | None = Field(default=None, gt=0)


class AgentProfile(_ConfigModel):
    agent_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    role_persona: str = Field(min_length=1)
    execution_parameters: AgentExecutionParams = Field(default_factory=AgentExecutionParams)
    assigned_tools: list[str] = Field(default_factory=list)
    assigned_skills: list[str] = Field(default_factory=list)
    # Principle ids (see agent_bench.principles), after FrameworkConfig.principles.
    principles: list[str] = Field(default_factory=list)
    principal: PrincipalConfig = Field(default_factory=PrincipalConfig)
    # Seat-level model override; None runs on base_compute_layer.
    compute: SeatCompute | None = None

    @property
    def identity(self) -> str:
        return self.principal.identity or f"rewind://agents/{self.agent_id}"


class TelemetryConfig(_ConfigModel):
    enabled: bool = True
    db_path: str = "logs/telemetry_metrics.db"


class FrameworkConfig(_ConfigModel):
    project_id: str = Field(min_length=1)
    active_domain_poc: str = Field(min_length=1)
    selected_communication_topology: Topology
    routing_mode: RoutingMode = "llm"
    skill_mode: SkillMode = "eager"
    prompt_mode: PromptMode = "isolated_scoped"
    # Principle ids every agent follows, ahead of each agent's own.
    principles: list[str] = Field(default_factory=list)
    base_compute_layer: ComputeConfig
    # Optional dedicated System-One classifier endpoint (e.g. OpenJev on vLLM or Flash-Lite)
    # used when routing_mode="decision"; None reuses the coordinator's provider.
    decision_compute: SeatCompute | None = None
    # Sanitize inter-agent messages against prompt-injection / viral contagion propagation.
    edge_firewall: bool = False
    agent_swarm_factory: list[AgentProfile] = Field(min_length=1)
    telemetry: TelemetryConfig = Field(default_factory=TelemetryConfig)

    @model_validator(mode="after")
    def _unique_agent_ids(self) -> FrameworkConfig:
        counts = Counter(p.agent_id for p in self.agent_swarm_factory)
        duplicates = sorted(agent_id for agent_id, n in counts.items() if n > 1)
        if duplicates:
            raise ValueError(f"Duplicate agent_id(s) in agent_swarm_factory: {duplicates}")
        return self

    def get_agent_profile(self, agent_id: str) -> AgentProfile:
        for profile in self.agent_swarm_factory:
            if profile.agent_id == agent_id:
                return profile
        raise KeyError(f"No agent profile with agent_id '{agent_id}'")


def load_config(path: str | Path) -> FrameworkConfig:
    """Load and validate a JSON runtime profile."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path.resolve()}")
    return FrameworkConfig.model_validate_json(path.read_text(encoding="utf-8"))
