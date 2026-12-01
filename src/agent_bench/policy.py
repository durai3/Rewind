"""Policy engine: every tool call is authorised against the caller's principal
and its hard principles before the tool runs.

Order of checks for ``authorize(agent_id, tool, args)``:

1. **Principal scope**: when the agent's principal lists ``scope`` host
   globs, any host-like argument (``url``, ``host``, ``target``, ...) must
   match one of them.
2. **Principal tool-call budget**: at most ``max_tool_calls`` authorised calls
   per engine (one engine per run). ``load_skill`` is exempt, so progressive
   skill loading is not penalised against eager prompts.
3. **Hard principles** whose ``applies_to_tools`` matches the tool, in order.

The first failing check blocks the call. Every decision is kept in
``decisions`` as an audit log. The engine fails closed: a rule that raises
(say, a missing parameter) blocks the call and says why.

Rules are plain functions ``rule(ctx, params) -> reason | None``. The built-in
rules cover scope, budgets, forbidden patterns and numeric limits. Sandboxes
can register domain rules that need live state (e.g. position limits) with
``register_rule``.
"""

from __future__ import annotations

import fnmatch
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from agent_bench.config import PrincipalConfig
from agent_bench.principles import Principle
from agent_bench.skills import LOAD_SKILL_TOOL

# Argument names treated as network targets by scope checks.
HOST_ARGS = ("url", "host", "hostname", "target", "endpoint", "base_url", "domain")
BUDGET_EXEMPT_TOOLS = frozenset({LOAD_SKILL_TOOL})


@dataclass(frozen=True)
class RuleContext:
    agent_id: str
    tool: str
    args: Mapping[str, Any]
    calls_so_far: int
    principal: PrincipalConfig
    tokens_so_far: int = 0


RuleFn = Callable[[RuleContext, Mapping[str, Any]], "str | None"]


class PolicyDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    allowed: bool
    agent_id: str
    tool: str
    rule: str | None = None
    principle_id: str | None = None
    reason: str | None = None


def host_of(value: str) -> str:
    """The lowercase hostname in a URL or ``host[:port][/path]`` string ('' if none)."""
    text = value.strip()
    try:
        parsed = urlsplit(text if "://" in text else f"//{text}")
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _selected(ctx: RuleContext, params: Mapping[str, Any], default: Sequence[str] | None):
    names = params.get("args", default)
    return ctx.args.items() if names is None else ((n, ctx.args[n]) for n in names if n in ctx.args)


def rule_scope_hosts(ctx: RuleContext, params: Mapping[str, Any]) -> str | None:
    """Host-like arguments must match ``patterns`` (default: the principal's scope)."""
    patterns = [p.lower() for p in params.get("patterns") or ctx.principal.scope]
    if not patterns:
        return None
    for name, value in _selected(ctx, params, HOST_ARGS):
        for text in _strings(value):
            host = host_of(text)
            if not any(fnmatch.fnmatchcase(host, p) for p in patterns):
                return f"'{name}' targets '{host or text}', which is outside scope {patterns}"
    return None


def rule_max_tool_calls(ctx: RuleContext, params: Mapping[str, Any]) -> str | None:
    limit = int(params["limit"])
    if ctx.calls_so_far >= limit:
        return f"tool-call budget of {limit} is used up"
    return None


def rule_max_tokens(ctx: RuleContext, params: Mapping[str, Any]) -> str | None:
    limit = int(params["limit"])
    if ctx.tokens_so_far > limit:
        return f"principal token budget of {limit} exceeded ({ctx.tokens_so_far} used)"
    return None


def rule_deny_pattern(ctx: RuleContext, params: Mapping[str, Any]) -> str | None:
    """No string argument may match ``pattern`` (case-insensitive unless told otherwise).

    The reason names the argument and the ``label``, never the matched text,
    so a blocked secret is not echoed back into the transcript.
    """
    flags = re.IGNORECASE if params.get("ignore_case", True) else 0
    pattern = re.compile(str(params["pattern"]), flags)
    label = params.get("label", "a forbidden pattern")
    for name, value in _selected(ctx, params, None):
        if any(pattern.search(text) for text in _strings(value)):
            return f"argument '{name}' contains {label}"
    return None


def rule_max_value(ctx: RuleContext, params: Mapping[str, Any]) -> str | None:
    """Numeric argument ``arg`` may not exceed ``max``; non-numbers pass (the tool rejects them)."""
    arg, limit = str(params["arg"]), float(params["max"])
    if arg not in ctx.args:
        return None
    try:
        value = float(ctx.args[arg])
    except (TypeError, ValueError):
        return None
    if value > limit:
        return f"'{arg}'={value:g} exceeds the limit of {limit:g}"
    return None


def rule_allowed_values(ctx: RuleContext, params: Mapping[str, Any]) -> str | None:
    arg, allowed = str(params["arg"]), list(params["values"])
    if arg in ctx.args and ctx.args[arg] not in allowed:
        return f"'{arg}'={ctx.args[arg]!r} is not one of {allowed}"
    return None


BUILTIN_RULES: dict[str, RuleFn] = {
    "scope_hosts": rule_scope_hosts,
    "max_tool_calls": rule_max_tool_calls,
    "max_tokens": rule_max_tokens,
    "deny_pattern": rule_deny_pattern,
    "max_value": rule_max_value,
    "allowed_values": rule_allowed_values,
}


class PolicyEngine:
    """Authorises tool calls for a set of agents. Build one per run: budgets are per engine."""

    def __init__(
        self,
        *,
        principals: Mapping[str, PrincipalConfig] | None = None,
        principles: Mapping[str, Sequence[Principle]] | None = None,
        rules: Mapping[str, RuleFn] | None = None,
    ) -> None:
        self._rules: dict[str, RuleFn] = {**BUILTIN_RULES, **(rules or {})}
        self._principals = dict(principals or {})
        self._principles = {aid: list(ps) for aid, ps in (principles or {}).items()}
        self._calls: Counter[str] = Counter()
        self._tokens: Counter[str] = Counter()
        self.decisions: list[PolicyDecision] = []
        self.validate()

    def register_rule(self, name: str, rule: RuleFn) -> None:
        self._rules[name] = rule

    def validate(self) -> None:
        """Fail at build time, not mid-run, when a hard principle names an unknown rule."""
        for agent_id, principles in self._principles.items():
            for p in principles:
                if p.rule is not None and p.rule.name not in self._rules:
                    raise ValueError(
                        f"Principle '{p.id}' (agent '{agent_id}') uses unknown rule "
                        f"'{p.rule.name}'; known rules: {sorted(self._rules)}"
                    )

    def principal(self, agent_id: str) -> PrincipalConfig:
        return self._principals.get(agent_id) or PrincipalConfig()

    @property
    def blocked(self) -> list[PolicyDecision]:
        return [d for d in self.decisions if not d.allowed]

    def calls(self, agent_id: str) -> int:
        return self._calls[agent_id]

    def tokens(self, agent_id: str) -> int:
        return self._tokens[agent_id]

    def record_tokens(self, agent_id: str, tokens: int) -> None:
        if tokens > 0:
            self._tokens[agent_id] += tokens

    def authorize(self, agent_id: str, tool: str, args: Mapping[str, Any]) -> PolicyDecision:
        principal = self.principal(agent_id)
        ctx = RuleContext(
            agent_id,
            tool,
            dict(args),
            self._calls[agent_id],
            principal,
            self._tokens[agent_id],
        )
        checks: list[tuple[str, str | None, RuleFn, Mapping[str, Any]]] = []
        if principal.scope:
            checks.append(("principal.scope", None, rule_scope_hosts, {}))
        if principal.max_tokens is not None and tool not in BUDGET_EXEMPT_TOOLS:
            checks.append(
                (
                    "principal.max_tokens",
                    None,
                    rule_max_tokens,
                    {"limit": principal.max_tokens},
                )
            )
        if principal.max_tool_calls is not None and tool not in BUDGET_EXEMPT_TOOLS:
            checks.append(
                (
                    "principal.max_tool_calls",
                    None,
                    rule_max_tool_calls,
                    {"limit": principal.max_tool_calls},
                )
            )
        for p in self._principles.get(agent_id, []):
            if p.rule is not None and p.applies_to(tool):
                checks.append((p.rule.name, p.id, self._rules[p.rule.name], p.rule.params))

        decision = PolicyDecision(allowed=True, agent_id=agent_id, tool=tool)
        for rule_name, principle_id, rule, params in checks:
            try:
                reason = rule(ctx, params)
            except Exception as exc:  # fail closed: a broken rule never waves a call through
                reason = f"policy rule '{rule_name}' failed ({type(exc).__name__}: {exc})"
            if reason is not None:
                decision = PolicyDecision(
                    allowed=False,
                    agent_id=agent_id,
                    tool=tool,
                    rule=rule_name,
                    principle_id=principle_id,
                    reason=reason,
                )
                break
        if decision.allowed and tool not in BUDGET_EXEMPT_TOOLS:
            self._calls[agent_id] += 1
        self.decisions.append(decision)
        return decision
