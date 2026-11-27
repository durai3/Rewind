"""Generic swarm agent and the factory that builds agents from a FrameworkConfig."""

from __future__ import annotations

import inspect
import json
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol, runtime_checkable

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, Tracer, TracerProvider
from pydantic import BaseModel, Field

from agent_bench.config import AgentProfile, FrameworkConfig
from agent_bench.events import emit
from agent_bench.llm import BaseLLMProvider, ChatMessage, create_llm_provider
from agent_bench.policy import PolicyEngine, RuleFn
from agent_bench.principles import Principle, PrincipleLibrary, principles_prompt
from agent_bench.skills import LOAD_SKILL_TOOL, SkillRegistry
from agent_bench.tool_parser import ToolCall as ParsedToolCall
from agent_bench.tool_parser import (
    extract_tool_calls,
    locate_tool_calls,
    object_at,
    parse_tool_call,
)

PREVIEW_CHARS = 256
TRACER_NAME = "agent_bench"
TOOL_CALL_PREFIX = "TOOL_CALL"
TOOL_RESULT_PREFIX = "TOOL_RESULT"
MAX_TOOL_CALLS_PER_ACT = 8
TOOL_OUTPUT_CHARS = 2000

Tool = Callable[..., Any]

# A tool parameter with this name is filled by the runtime with the calling
# agent's id, overriding anything the model sends, so agents cannot act as
# each other. It is hidden from the tool manifest.
AGENT_ID_PARAM = "agent_id"

_TOOL_CALL_LINE = re.compile(rf"^[ \t]*{TOOL_CALL_PREFIX}[ \t]+(.+?)[ \t]*$", re.MULTILINE)


def _preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def describe_tools(tools: Mapping[str, Tool]) -> str:
    """System-prompt section listing the tools and the TOOL_CALL line protocol."""
    lines = [
        "## Tools",
        "",
        "Call a tool by writing a line on its own:",
        f'{TOOL_CALL_PREFIX} {{"tool": "<name>", "args": {{"<param>": "<value>"}}}}',
        f"Each result is appended to your reply as a {TOOL_RESULT_PREFIX} line.",
        "",
    ]
    for name, tool in tools.items():
        try:
            try:
                sig = inspect.signature(tool, eval_str=True)
            except NameError:  # an annotation that cannot be resolved at runtime
                sig = inspect.signature(tool)
            params = [p for p in sig.parameters.values() if p.name != AGENT_ID_PARAM]
            signature = str(sig.replace(parameters=params))
        except (TypeError, ValueError):
            signature = "(...)"
        summary = (inspect.getdoc(tool) or "").partition("\n")[0]
        lines.append(f"- {name}{signature}" + (f": {summary}" if summary else ""))
    return "\n".join(lines)


def _takes_agent_id(tool: Tool) -> bool:
    try:
        return AGENT_ID_PARAM in inspect.signature(tool).parameters
    except (TypeError, ValueError):
        return False


class ToolCall(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    output: str
    ok: bool
    # Set when the policy engine refused the call; the tool never ran.
    blocked: bool = False
    policy_rule: str | None = None
    principle_id: str | None = None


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
    tool_calls: list[ToolCall] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@runtime_checkable
class Participant(Protocol):
    """What a topology needs from an agent: SwarmAgent and every adapter conform.

    ``tracer`` is optional; when present, topologies use it as their default.
    """

    agent_id: str

    @property
    def role_description(self) -> str: ...

    async def act(
        self, message: str, sender_id: str = "SYSTEM", run_id: str = "default"
    ) -> AgentMessage: ...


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
    adapter_type: ClassVar[str] = "native"

    def __init__(
        self,
        profile: AgentProfile,
        llm_provider: BaseLLMProvider,
        *,
        system_prompt: str | None = None,
        tools: Mapping[str, Tool] | None = None,
        tracer: Tracer | None = None,
        token_budget: TokenBudget | None = None,
        policy: PolicyEngine | None = None,
    ) -> None:
        self.agent_id = profile.agent_id
        self.profile = profile
        self.llm_provider = llm_provider
        self.system_prompt = system_prompt if system_prompt is not None else profile.role_persona
        self.tools: dict[str, Tool] = dict(tools or {})
        self.tracer = tracer or trace.get_tracer(TRACER_NAME)
        self.token_budget = token_budget
        self.policy = policy

    def __repr__(self) -> str:
        return f"SwarmAgent(agent_id={self.agent_id!r}, model={self.llm_provider.model!r})"

    @property
    def role_description(self) -> str:
        return self.profile.role_persona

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
                    "adapter_type": self.adapter_type,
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

            tool_calls = await self._run_tool_calls(response.content, run_id)
            content = response.content + "".join(
                f"\n{TOOL_RESULT_PREFIX} "
                + json.dumps({"tool": c.tool, "ok": c.ok, "output": c.output})
                for c in tool_calls
            )
            span.set_attributes(
                {
                    "model": response.model,
                    "prompt_tokens": response.prompt_tokens,
                    "completion_tokens": response.completion_tokens,
                    "latency_ms": response.latency_ms,
                    "output_preview": _preview(content),
                }
            )
            if tool_calls:
                span.set_attribute("tool_calls", len(tool_calls))
            span.set_status(Status(StatusCode.OK))

            ctx = span.get_span_context()
            return AgentMessage(
                run_id=run_id,
                sender_id=self.agent_id,
                recipient_id=sender_id,
                content=content,
                model=response.model,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
                latency_ms=response.latency_ms,
                trace_id=format(ctx.trace_id, "032x") if ctx.is_valid else None,
                span_id=format(ctx.span_id, "016x") if ctx.is_valid else None,
                tool_calls=tool_calls,
            )

    async def _run_tool_calls(self, reply: str, run_id: str = "default") -> list[ToolCall]:
        """Run the tool calls in ``reply`` (single step, at most MAX_TOOL_CALLS_PER_ACT).

        ``TOOL_CALL`` lines are the documented protocol: every one is run, and a
        malformed line or unknown tool becomes a failed ToolCall the model sees.
        Elsewhere in the reply, tool-call JSON that real models emit instead
        (fenced, bare, inside prose, or as an array) is found by ``tool_parser``
        and run only when it names one of this agent's tools, so stray JSON is
        never mistaken for a call. Calls run in reply order. Results are
        JSON-encoded when appended to the reply, so tool output can never forge
        a TOOL_CALL line downstream. Tool errors are reported, not raised.
        """
        # (offset, request, came from a TOOL_CALL line)
        requests: list[tuple[int, str | ParsedToolCall, bool]] = []
        remainder = reply
        consumed = 0
        for match in _TOOL_CALL_LINE.finditer(reply):
            if match.start() < consumed:
                continue  # inside the multi-line payload of an earlier call
            request: str | ParsedToolCall = match.group(1)
            end = match.end()
            # A payload may span lines (code with real newlines in a string value).
            spanning = object_at(reply, match.start(1))
            if spanning is not None and (call := parse_tool_call(spanning[1])) is not None:
                request, end = call, spanning[0] + 1
            requests.append((match.start(), request, True))
            consumed = end
            # Blank the call in place so offsets stay comparable for the JSON scan.
            remainder = remainder[: match.start()] + " " * (end - match.start()) + remainder[end:]
        requests += [
            (offset, call, False)
            for offset, call in locate_tool_calls(remainder)
            if call.tool in self.tools
        ]
        requests.sort(key=lambda item: item[0])

        calls = []
        for _, request, from_line in requests[:MAX_TOOL_CALLS_PER_ACT]:
            with self.tracer.start_as_current_span("tool.call") as span:
                call = await self._run_tool_call(request)
                span.set_attributes(
                    {
                        "run_id": run_id,
                        "agent_id": self.agent_id,
                        "tool_name": call.tool,
                        "call_format": "tool_call_line" if from_line else "json",
                        "args_preview": _preview(json.dumps(call.args, default=str)),
                        "ok": call.ok,
                        "success": call.ok,
                        "output_preview": _preview(call.output),
                    }
                )
                if self.policy is not None:
                    span.set_attribute("policy.decision", "block" if call.blocked else "allow")
                if call.blocked:
                    span.set_attribute("policy.rule", call.policy_rule or "")
                    if call.principle_id:
                        span.set_attribute("policy.principle", call.principle_id)
                if not call.ok:
                    span.set_attribute("error", _preview(call.output))
                span.set_status(Status(StatusCode.OK if call.ok else StatusCode.ERROR))
            calls.append(call)
            self._emit_tool_events(call, run_id)
        return calls

    def _emit_tool_events(self, call: ToolCall, run_id: str) -> None:
        emit(
            "TOOL_CALL_RESULT",
            run_id=run_id,
            agent_id=self.agent_id,
            tool=call.tool,
            ok=call.ok,
            blocked=call.blocked,
            args_preview=_preview(json.dumps(call.args, default=str)),
            output_preview=_preview(call.output),
        )
        if call.blocked:
            emit(
                "POLICY_BLOCKED",
                run_id=run_id,
                agent_id=self.agent_id,
                tool=call.tool,
                rule=call.policy_rule,
                principle_id=call.principle_id,
                reason=call.output,
            )
        elif call.ok and call.tool == LOAD_SKILL_TOOL:
            emit(
                "SKILL_LOADED",
                run_id=run_id,
                agent_id=self.agent_id,
                skill=str(call.args.get("name", "")),
                chars=len(call.output),
            )

    async def _run_tool_call(self, request: str | ParsedToolCall) -> ToolCall:
        parsed = request if isinstance(request, ParsedToolCall) else _parse_tool_call_line(request)
        if parsed is None:
            output = f"error: malformed {TOOL_CALL_PREFIX}: {request}"
            return ToolCall(tool="?", output=output, ok=False)

        name, args = parsed.tool, parsed.args
        tool = self.tools.get(name)
        if tool is None:
            available = sorted(self.tools) or "none"
            output = f"error: tool '{name}' is not available to {self.agent_id} ({available})"
            return ToolCall(tool=name, args=args, output=output, ok=False)
        if self.policy is not None:
            # Authorise the arguments the model sent, before the runtime adds agent_id.
            decision = self.policy.authorize(self.agent_id, name, args)
            if not decision.allowed:
                return ToolCall(
                    tool=name,
                    args=args,
                    output=f"blocked by policy ({decision.rule}): {decision.reason}",
                    ok=False,
                    blocked=True,
                    policy_rule=decision.rule,
                    principle_id=decision.principle_id,
                )
        args, ignored = _fit_arguments(tool, args)
        # Models often add arguments a tool does not take; drop them and say so.
        note = f"(ignored unknown argument(s): {', '.join(ignored)})\n" if ignored else ""
        if _takes_agent_id(tool):
            args = {**args, AGENT_ID_PARAM: self.agent_id}
        try:
            result = tool(**args)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:  # tool failures are reported to the model, not raised
            output = f"{note}error: {type(exc).__name__}: {exc}"
            return ToolCall(tool=name, args=args, output=output, ok=False)
        output = note + str(result)
        # A skill body is the instructions themselves; cutting it would bias the
        # progressive-vs-eager comparison, so load_skill output is never truncated.
        if len(output) > TOOL_OUTPUT_CHARS and name != LOAD_SKILL_TOOL:
            output = output[: TOOL_OUTPUT_CHARS - 3] + "..."
        return ToolCall(tool=name, args=args, output=output, ok=True)


def _fit_arguments(tool: Tool, args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """``args`` without names the tool cannot accept, and the names dropped.

    ``agent_id`` is always dropped: the runtime fills it in, so a model can
    never act as another agent. Tools taking ``**kwargs`` keep everything else.
    """
    try:
        params = inspect.signature(tool).parameters
    except (TypeError, ValueError):
        return args, []
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return args, []
    accepted = {n for n in params if n != AGENT_ID_PARAM}
    ignored = sorted(k for k in args if k not in accepted and k != AGENT_ID_PARAM)
    return {k: v for k, v in args.items() if k in accepted}, ignored


def _parse_tool_call_line(raw: str) -> ParsedToolCall | None:
    """The call on a TOOL_CALL line: strict JSON first, then the resilient parser
    (fences, trailing commas, single quotes), which must find exactly one call."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = None
    if (
        isinstance(payload, dict)
        and isinstance(payload.get("tool"), str)
        and isinstance(payload.get("args", {}), dict)
    ):
        # Unvalidated, so an empty name reaches the "not available" error like any other.
        return ParsedToolCall.model_construct(tool=payload["tool"], args=payload.get("args", {}))
    found = extract_tool_calls(raw)
    return found[0] if len(found) == 1 else None


class AgentFactory:
    """Builds every agent in ``config.agent_swarm_factory``.

    All agents share one LLM provider (created from ``base_compute_layer``
    unless one is injected), one TokenBudget, and one PolicyEngine per
    ``build()`` call. Principles come from ``principle_library`` (default: the
    ``principles/`` directory, read only when a profile names any principle);
    ``policy_rules`` adds domain rules that hard principles can reference.
    """

    def __init__(
        self,
        config: FrameworkConfig,
        skill_registry: SkillRegistry,
        tool_registry: Mapping[str, Tool] | None = None,
        *,
        llm_provider: BaseLLMProvider | None = None,
        tracer_provider: TracerProvider | None = None,
        principle_library: PrincipleLibrary | None = None,
        policy_rules: Mapping[str, RuleFn] | None = None,
    ) -> None:
        self.config = config
        self.skill_registry = skill_registry
        self.tool_registry: dict[str, Tool] = dict(tool_registry or {})
        # An injected provider serves every seat (tests, mock sweeps); otherwise
        # seats with a ``compute`` override get providers of their own.
        self._injected_provider = llm_provider is not None
        self.llm_provider = llm_provider or create_llm_provider(config.base_compute_layer)
        self._seat_providers: dict[str, BaseLLMProvider] = {}
        self.tracer_provider = tracer_provider
        self._principle_library = principle_library
        self.policy_rules: dict[str, RuleFn] = dict(policy_rules or {})

    @property
    def principle_library(self) -> PrincipleLibrary:
        if self._principle_library is None:
            self._principle_library = PrincipleLibrary()
        return self._principle_library

    def provider_for(self, profile: AgentProfile) -> BaseLLMProvider:
        """The LLM provider for ``profile``'s seat, created once per distinct override."""
        if profile.compute is None or self._injected_provider:
            return self.llm_provider
        resolved = profile.compute.resolve(self.config.base_compute_layer)
        if resolved == self.config.base_compute_layer:
            return self.llm_provider
        key = resolved.model_dump_json()
        if key not in self._seat_providers:
            self._seat_providers[key] = create_llm_provider(resolved)
        return self._seat_providers[key]

    @property
    def providers(self) -> list[BaseLLMProvider]:
        return [self.llm_provider, *self._seat_providers.values()]

    async def aclose(self) -> None:
        """Close the providers this factory created (an injected one belongs to the caller)."""
        owned = list(self._seat_providers.values())
        if not self._injected_provider:
            owned.insert(0, self.llm_provider)
        for provider in owned:
            await provider.aclose()

    def principles_for(self, profile: AgentProfile) -> list[Principle]:
        ids = [*self.config.principles, *profile.principles]
        return self.principle_library.resolve(ids) if ids else []

    def build_policy(self, profiles: Sequence[AgentProfile] | None = None) -> PolicyEngine:
        """One engine for ``profiles`` (default: the whole swarm)."""
        profiles = list(self.config.agent_swarm_factory if profiles is None else profiles)
        return PolicyEngine(
            principals={p.agent_id: p.principal for p in profiles},
            principles={p.agent_id: self.principles_for(p) for p in profiles},
            rules=self.policy_rules,
        )

    def _resolve_tools(self, profile: AgentProfile) -> dict[str, Tool]:
        missing = [name for name in profile.assigned_tools if name not in self.tool_registry]
        if missing:
            raise ValueError(
                f"Agent '{profile.agent_id}' requests unregistered tool(s) {missing}; "
                f"registered tools: {sorted(self.tool_registry) or 'none'}"
            )
        return {name: self.tool_registry[name] for name in profile.assigned_tools}

    def build_agent(
        self,
        profile: AgentProfile,
        *,
        token_budget: TokenBudget | None = None,
        policy: PolicyEngine | None = None,
    ) -> SwarmAgent:
        """Build one agent. Without ``policy`` it gets an engine of its own."""
        provider = self.tracer_provider or trace.get_tracer_provider()
        tools = self._resolve_tools(profile)
        mode = self.config.skill_mode
        persona = profile.role_persona.strip()
        stated = principles_prompt(self.principles_for(profile))
        if stated:
            persona += "\n\n" + stated
        system_prompt = self.skill_registry.build_system_prompt(
            persona, profile.assigned_skills, mode=mode
        )
        if mode == "progressive" and profile.assigned_skills:
            if LOAD_SKILL_TOOL in tools:
                raise ValueError(
                    f"Agent '{profile.agent_id}': '{LOAD_SKILL_TOOL}' is reserved for "
                    "progressive skill loading"
                )
            tools[LOAD_SKILL_TOOL] = self.skill_registry.make_loader(profile.assigned_skills)
        if tools:
            system_prompt += "\n\n" + describe_tools(tools)
        return SwarmAgent(
            profile,
            self.provider_for(profile),
            system_prompt=system_prompt,
            tools=tools,
            tracer=provider.get_tracer(TRACER_NAME),
            token_budget=token_budget,
            policy=policy if policy is not None else self.build_policy([profile]),
        )

    def build(self) -> dict[str, SwarmAgent]:
        budget = TokenBudget(self.config.base_compute_layer.max_token_budget_per_session)
        policy = self.build_policy()
        return {
            profile.agent_id: self.build_agent(profile, token_budget=budget, policy=policy)
            for profile in self.config.agent_swarm_factory
        }
