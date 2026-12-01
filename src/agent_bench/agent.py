"""Generic swarm agent and the factory that builds agents from a FrameworkConfig."""

from __future__ import annotations

import inspect
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol, runtime_checkable

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, Tracer, TracerProvider
from pydantic import BaseModel, Field

from agent_bench.config import (
    AgentProfile,
    ComputeConfig,
    FrameworkConfig,
    ToolCallingMode,
)
from agent_bench.events import emit
from agent_bench.llm import (
    BaseLLMProvider,
    ChatMessage,
    NativeToolCall,
    ToolSpec,
    create_llm_provider,
)
from agent_bench.policy import PolicyEngine, RuleFn
from agent_bench.principles import Principle, PrincipleLibrary, principles_prompt
from agent_bench.prompts import STRUCTURED_HANDSHAKE_PROMPT, build_monolithic_persona
from agent_bench.skills import LOAD_SKILL_TOOL, SkillRegistry
from agent_bench.tool_parser import ToolCall as ParsedToolCall
from agent_bench.tool_parser import (
    extract_tool_calls,
    locate_tool_calls,
    object_at,
    parse_tool_call,
)
from agent_bench.tool_schema import AGENT_ID_PARAM, Tool, tool_spec

# Tool and AGENT_ID_PARAM (the runtime-filled parameter hidden from models) live
# beside the schema generator so the MCP bridge shares them; importing them from
# this module keeps working.

PREVIEW_CHARS = 256
TRACER_NAME = "agent_bench"
TOOL_CALL_PREFIX = "TOOL_CALL"
TOOL_RESULT_PREFIX = "TOOL_RESULT"
MAX_TOOL_CALLS_PER_ACT = 8
# Native mode: rounds of call -> result -> continue within one act (see SwarmAgent.act).
MAX_TOOL_STEPS = 4
TOOL_OUTPUT_CHARS = 2000

# How a tool call reached the runtime, as recorded on its ``tool.call`` span.
CALL_FORMAT_LINE = "tool_call_line"
CALL_FORMAT_JSON = "json"
CALL_FORMAT_NATIVE = "native"

_TOOL_CALL_LINE = re.compile(
    rf"^[ \t]*{TOOL_CALL_PREFIX}[ \t]+(.+?)[ \t]*$", re.MULTILINE
)


def _preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def describe_tools(tools: Mapping[str, Tool], *, native: bool = False) -> str:
    """System-prompt section listing the tools and how to call them.

    In text mode it teaches the TOOL_CALL line protocol. With ``native`` the
    provider receives the tool schemas through its function-calling API, so
    the prompt only lists the tools for context: TOOL_CALL instructions there
    would invite the model to write calls as text instead. It also states the
    step budget, so the model does not spend every step on lookups.
    """
    if native:
        how = [
            "Call tools through the function-calling interface.",
            (
                f"You see each result and can call again, for up to {MAX_TOOL_STEPS} steps in this "
                "turn. Make independent calls together, use what your input already tells you, "
                "and finish with a plain reply (no calls) that hands over your work."
            ),
        ]
    else:
        how = [
            "Call a tool by writing a line on its own:",
            f'{TOOL_CALL_PREFIX} {{"tool": "<name>", "args": {{"<param>": "<value>"}}}}',
            f"Each result is appended to your reply as a {TOOL_RESULT_PREFIX} line.",
        ]
    lines = ["## Tools", "", *how, ""]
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


def resolve_tool_calling(
    mode: ToolCallingMode, provider: BaseLLMProvider, has_tools: bool = True
) -> bool:
    """Whether an agent in ``mode`` on ``provider`` calls tools natively.

    ``auto`` is native exactly when the provider supports it and there are
    tools to declare. ``native`` on a provider without support is a
    configuration error, raised here so it fails at build time rather than
    silently benchmarking the text protocol under a native label.
    """
    if mode == "native" and not provider.supports_native_tools:
        raise ValueError(
            f"tool_calling='native' but {type(provider).__name__} "
            f"(model '{provider.model}') does not support native tool calls"
        )
    return has_tools and mode != "text" and provider.supports_native_tools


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
        tool_calling: ToolCallingMode = "auto",
    ) -> None:
        self.agent_id = profile.agent_id
        self.profile = profile
        self.llm_provider = llm_provider
        self.system_prompt = (
            system_prompt if system_prompt is not None else profile.role_persona
        )
        self.tools: dict[str, Tool] = dict(tools or {})
        self.tracer = tracer or trace.get_tracer(TRACER_NAME)
        self.token_budget = token_budget
        self.principal_budget: TokenBudget | None = (
            TokenBudget(profile.principal.max_tokens)
            if profile.principal.max_tokens is not None
            else None
        )
        self.policy = policy
        self.tool_calling: ToolCallingMode = tool_calling
        resolve_tool_calling(tool_calling, llm_provider)  # validates "native" up front
        # name -> (tool, spec): specs are rebuilt only when a tool is swapped.
        self._spec_cache: dict[str, tuple[Tool, ToolSpec]] = {}

    def __repr__(self) -> str:
        return (
            f"SwarmAgent(agent_id={self.agent_id!r}, model={self.llm_provider.model!r})"
        )

    @property
    def role_description(self) -> str:
        return self.profile.role_persona

    @property
    def uses_native_tools(self) -> bool:
        """True when this agent's tools go to the provider's function-calling API."""
        return resolve_tool_calling(
            self.tool_calling, self.llm_provider, bool(self.tools)
        )

    def tool_specs(self) -> list[ToolSpec]:
        """Native declarations of this agent's tools (``agent_id`` hidden)."""
        specs = []
        for name, tool in self.tools.items():
            cached = self._spec_cache.get(name)
            if cached is None or cached[0] is not tool:
                cached = self._spec_cache[name] = (tool, tool_spec(name, tool))
            specs.append(cached[1])
        return specs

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
            if self.principal_budget is not None:
                self.principal_budget.check()

            params = self.profile.execution_parameters
            native = self.uses_native_tools
            # ``tools`` is passed only in native mode, so providers written
            # before native tool calling (no such parameter) keep working.
            extra: dict[str, Any] = {"tools": self.tool_specs()} if native else {}
            messages = [
                ChatMessage(role="system", content=self.system_prompt),
                ChatMessage(role="user", content=message),
            ]
            # Text mode is one step: calls run after the reply. Function-calling models
            # expect to see results, so native mode feeds them back as a follow-up turn
            # (plain user/assistant messages, so every provider takes it the same way)
            # until the model stops calling, repeats itself, or runs out of steps or budget.
            parts: list[str] = []
            tool_calls: list[ToolCall] = []
            prompt_tokens = completion_tokens = native_count = steps = 0
            latency_ms = 0.0
            previous: list[str] | None = None
            for step in range(MAX_TOOL_STEPS if native else 1):
                if (
                    step
                    and self.token_budget is not None
                    and self.token_budget.remaining <= 0
                ):
                    break
                response = await self.llm_provider.generate(
                    messages,
                    temperature=params.temperature,
                    max_output_tokens=params.max_output_tokens,
                    **extra,
                )
                if self.token_budget is not None:
                    self.token_budget.consume(response.total_tokens)
                if self.principal_budget is not None:
                    self.principal_budget.consume(response.total_tokens)
                if self.policy is not None:
                    self.policy.record_tokens(self.agent_id, response.total_tokens)
                steps += 1
                prompt_tokens += response.prompt_tokens
                completion_tokens += response.completion_tokens
                latency_ms += response.latency_ms
                keys = [_call_key(c.name, c.arguments) for c in response.tool_calls]
                if native and step and keys and keys == previous:
                    # The same calls again: the model is looping, not progressing.
                    if response.content:
                        parts.append(response.content)
                    break
                previous = keys
                native_count += len(response.tool_calls) if native else 0
                calls = await self._run_tool_calls(
                    response.content,
                    run_id,
                    native_calls=response.tool_calls if native else (),
                )
                tool_calls.extend(calls)
                results = [
                    f"{TOOL_RESULT_PREFIX} "
                    + json.dumps({"tool": c.tool, "ok": c.ok, "output": c.output})
                    for c in calls
                ]
                # A native-only reply has no text; its results then start the content.
                parts.append(
                    "\n".join(
                        [response.content, *results] if response.content else results
                    )
                )
                if not (native and response.tool_calls):
                    break
                said = response.content or "\n".join(
                    f"(called {c.tool} {json.dumps(c.args, default=str)})"
                    for c in calls
                )
                messages += [
                    ChatMessage(role="assistant", content=said),
                    ChatMessage(
                        role="user",
                        content="\n".join(
                            [
                                "Tool results:",
                                *results,
                                "",
                                (
                                    "Continue: make any further calls your task needs, or reply "
                                    "without calls to hand over your work."
                                ),
                            ]
                        ),
                    ),
                ]
            content = "\n".join(p for p in parts if p)
            span.set_attributes(
                {
                    "model": response.model,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "latency_ms": latency_ms,
                    "output_preview": _preview(content),
                }
            )
            if tool_calls:
                span.set_attribute("tool_calls", len(tool_calls))
            if native:
                span.set_attribute("tool_calling", CALL_FORMAT_NATIVE)
                span.set_attribute("native_tool_calls", native_count)
                span.set_attribute("tool_steps", steps)
            span.set_status(Status(StatusCode.OK))

            ctx = span.get_span_context()
            return AgentMessage(
                run_id=run_id,
                sender_id=self.agent_id,
                recipient_id=sender_id,
                content=content,
                model=response.model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
                trace_id=format(ctx.trace_id, "032x") if ctx.is_valid else None,
                span_id=format(ctx.span_id, "016x") if ctx.is_valid else None,
                tool_calls=tool_calls,
            )

    async def _run_tool_calls(
        self,
        reply: str,
        run_id: str = "default",
        *,
        native_calls: Sequence[NativeToolCall] = (),
    ) -> list[ToolCall]:
        """Run the tool calls in ``reply`` (single step, at most MAX_TOOL_CALLS_PER_ACT).

        ``TOOL_CALL`` lines are the documented protocol: every one is run, and a
        malformed line or unknown tool becomes a failed ToolCall the model sees.
        Elsewhere in the reply, tool-call JSON that real models emit instead
        (fenced, bare, inside prose, or as an array) is found by ``tool_parser``
        and run only when it names one of this agent's tools, so stray JSON is
        never mistaken for a call. Calls run in reply order. Results are
        JSON-encoded when appended to the reply, so tool output can never forge
        a TOOL_CALL line downstream. Tool errors are reported, not raised.

        ``native_calls`` (from the provider's function-calling API) run first,
        through the same policy and execution path. Models sometimes also write
        the call into their text; a text call identical to a native one (same
        tool, same arguments) is that echo and is not run a second time.
        """
        text_calls = self._text_tool_calls(reply)
        unclaimed = [
            _call_key(c.name, c.arguments) for c in native_calls if c.error is None
        ]
        requests: list[tuple[str, str | ParsedToolCall | NativeToolCall]] = [
            (CALL_FORMAT_NATIVE, call) for call in native_calls
        ]
        for call_format, request in text_calls:
            if isinstance(request, ParsedToolCall):
                key = _call_key(request.tool, request.args)
                if key in unclaimed:
                    unclaimed.remove(key)  # one text echo per native call
                    continue
            requests.append((call_format, request))

        calls = []
        for call_format, request in requests[:MAX_TOOL_CALLS_PER_ACT]:
            with self.tracer.start_as_current_span("tool.call") as span:
                call = await self._run_request(request)
                span.set_attributes(
                    {
                        "run_id": run_id,
                        "agent_id": self.agent_id,
                        "tool_name": call.tool,
                        "call_format": call_format,
                        "args_preview": _preview(json.dumps(call.args, default=str)),
                        "ok": call.ok,
                        "success": call.ok,
                        "output_preview": _preview(call.output),
                    }
                )
                if self.policy is not None:
                    span.set_attribute(
                        "policy.decision", "block" if call.blocked else "allow"
                    )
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

    async def _run_request(
        self, request: str | ParsedToolCall | NativeToolCall
    ) -> ToolCall:
        if not isinstance(request, NativeToolCall):
            return await self._run_tool_call(request)
        if request.error is not None:
            name = request.name or "?"
            output = f"error: malformed native call to '{name}': {request.error}"
            return ToolCall(tool=name, output=output, ok=False)
        parsed = ParsedToolCall.model_construct(
            tool=request.name, args=dict(request.arguments)
        )
        return await self._run_tool_call(parsed)

    def _text_tool_calls(self, reply: str) -> list[tuple[str, str | ParsedToolCall]]:
        """The calls written in ``reply`` as (call_format, request), in reply order.

        A request is the raw TOOL_CALL payload when it could not be parsed, so
        ``_run_tool_call`` can report it as malformed.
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
            if (
                spanning is not None
                and (call := parse_tool_call(spanning[1])) is not None
            ):
                request, end = call, spanning[0] + 1
            requests.append((match.start(), request, True))
            consumed = end
            # Blank the call in place so offsets stay comparable for the JSON scan.
            remainder = (
                remainder[: match.start()]
                + " " * (end - match.start())
                + remainder[end:]
            )
        requests += [
            (offset, call, False)
            for offset, call in locate_tool_calls(remainder)
            if call.tool in self.tools
        ]
        requests.sort(key=lambda item: item[0])
        return [
            (CALL_FORMAT_LINE if from_line else CALL_FORMAT_JSON, request)
            for _, request, from_line in requests
        ]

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
        parsed = (
            request
            if isinstance(request, ParsedToolCall)
            else _parse_tool_call_line(request)
        )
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
        note = (
            f"(ignored unknown argument(s): {', '.join(ignored)})\n" if ignored else ""
        )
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


def _call_key(tool: str, args: Mapping[str, Any]) -> str:
    """Identity of a call for de-duplication: tool name plus canonical arguments."""
    return json.dumps([tool, args], sort_keys=True, default=str)


def _fit_arguments(
    tool: Tool, args: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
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
        return ParsedToolCall.model_construct(
            tool=payload["tool"], args=payload.get("args", {})
        )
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
        self.llm_provider = llm_provider or create_llm_provider(
            config.base_compute_layer
        )
        self._seat_providers: dict[str, BaseLLMProvider] = {}
        self.tracer_provider = tracer_provider
        self._principle_library = principle_library
        self.policy_rules: dict[str, RuleFn] = dict(policy_rules or {})

    @property
    def principle_library(self) -> PrincipleLibrary:
        if self._principle_library is None:
            self._principle_library = PrincipleLibrary()
        return self._principle_library

    def compute_for(self, profile: AgentProfile) -> ComputeConfig:
        """``profile``'s seat compute: its override resolved against the base layer."""
        base = self.config.base_compute_layer
        return base if profile.compute is None else profile.compute.resolve(base)

    def provider_for(self, profile: AgentProfile) -> BaseLLMProvider:
        """The LLM provider for ``profile``'s seat, created once per distinct override."""
        if profile.compute is None or self._injected_provider:
            return self.llm_provider
        base = self.config.base_compute_layer
        # tool_calling is how the agent uses a provider, not part of the provider.
        resolved = self.compute_for(profile).model_copy(
            update={"tool_calling": base.tool_calling}
        )
        if resolved == base:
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

    def build_policy(
        self, profiles: Sequence[AgentProfile] | None = None
    ) -> PolicyEngine:
        """One engine for ``profiles`` (default: the whole swarm)."""
        profiles = list(
            self.config.agent_swarm_factory if profiles is None else profiles
        )
        return PolicyEngine(
            principals={p.agent_id: p.principal for p in profiles},
            principles={p.agent_id: self.principles_for(p) for p in profiles},
            rules=self.policy_rules,
        )

    def _resolve_tools(self, profile: AgentProfile) -> dict[str, Tool]:
        missing = [
            name for name in profile.assigned_tools if name not in self.tool_registry
        ]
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
        prompt_mode = self.config.prompt_mode
        if prompt_mode == "shared_monolithic":
            persona = build_monolithic_persona(profile, self.config.agent_swarm_factory)
        else:
            persona = profile.role_persona.strip()
        stated = principles_prompt(self.principles_for(profile))
        if stated:
            persona += "\n\n" + stated
        system_prompt = self.skill_registry.build_system_prompt(
            persona, profile.assigned_skills, mode=mode
        )
        if prompt_mode == "structured_handshake":
            system_prompt += "\n\n" + STRUCTURED_HANDSHAKE_PROMPT
        if mode == "progressive" and profile.assigned_skills:
            if LOAD_SKILL_TOOL in tools:
                raise ValueError(
                    f"Agent '{profile.agent_id}': '{LOAD_SKILL_TOOL}' is reserved for "
                    "progressive skill loading"
                )
            tools[LOAD_SKILL_TOOL] = self.skill_registry.make_loader(
                profile.assigned_skills
            )
        llm = self.provider_for(profile)
        mode = self.compute_for(profile).tool_calling
        try:
            native = resolve_tool_calling(mode, llm, bool(tools))
        except ValueError as exc:
            raise ValueError(f"Agent '{profile.agent_id}': {exc}") from exc
        if tools:
            system_prompt += "\n\n" + describe_tools(tools, native=native)
        return SwarmAgent(
            profile,
            llm,
            system_prompt=system_prompt,
            tools=tools,
            tracer=provider.get_tracer(TRACER_NAME),
            token_budget=token_budget,
            policy=policy if policy is not None else self.build_policy([profile]),
            # Pinned to what the prompt was written for, so they cannot disagree.
            tool_calling="native" if native else "text",
        )

    def build(self) -> dict[str, SwarmAgent]:
        budget = TokenBudget(
            self.config.base_compute_layer.max_token_budget_per_session
        )
        policy = self.build_policy()
        return {
            profile.agent_id: self.build_agent(
                profile, token_budget=budget, policy=policy
            )
            for profile in self.config.agent_swarm_factory
        }
