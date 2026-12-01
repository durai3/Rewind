"""Sandboxed execution environment and deterministic ground-truth grader for customer teams."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, ClassVar

from agent_bench.agent import AGENT_ID_PARAM, Tool
from agent_bench.intake.spec import (
    CustomerTask,
    CustomerToolSpec,
    GraderRule,
    HardRuleSpec,
    TeamSpec,
)
from agent_bench.principles import Principle, PrincipleLibrary
from agent_bench.sandboxes.base import BaseSandbox, SandboxEvaluation
from agent_bench.topologies import RunResult


class InMemoryPrincipleLibrary(PrincipleLibrary):
    """Combines on-disk global/domain principles with customer Gate-3 hard rules."""

    def __init__(
        self,
        custom_principles: Sequence[Principle] = (),
        *,
        base_dir: str | Path | None = None,
    ) -> None:
        super().__init__(base_dir or "principles")
        self._custom = {p.id: p for p in custom_principles}

    def _merged(self) -> dict[str, Principle]:
        base = dict(self._load()) if self.principles_dir.is_dir() else {}
        return base | self._custom

    def available(self) -> list[str]:
        return sorted(self._merged())

    def get(self, principle_id: str) -> Principle:
        merged = self._merged()
        if principle_id not in merged:
            raise KeyError(f"Unknown principle '{principle_id}'")
        return merged[principle_id]

    def resolve(self, principle_ids: Iterable[str]) -> list[Principle]:
        return [self.get(pid) for pid in dict.fromkeys(principle_ids)]


def build_principle_library(
    hard_rules: Sequence[HardRuleSpec],
    *,
    principles_dir: str | Path | None = None,
) -> InMemoryPrincipleLibrary:
    return InMemoryPrincipleLibrary([r.to_principle() for r in hard_rules], base_dir=principles_dir)


def _make_stub_tool(spec: CustomerToolSpec, call_log: list[dict[str, Any]]) -> Tool:
    """Create a real callable with explicit signature so native tool schemas match ``spec``."""
    params = [p for p in spec.parameters if p and p != AGENT_ID_PARAM] or ["query"]

    def _tool_impl(**kwargs: Any) -> str:
        caller = str(kwargs.pop(AGENT_ID_PARAM, "UNKNOWN"))
        record: dict[str, Any] = {
            "agent_id": caller,
            "tool": spec.name,
            "args": dict(kwargs),
        }
        try:
            rendered = json.loads(spec.mock_response)
            if isinstance(rendered, dict):
                payload = rendered | {"tool": spec.name, "echo_args": dict(kwargs)}
                output = json.dumps(payload)
            else:
                output = spec.mock_response
        except json.JSONDecodeError:
            output = f"{spec.mock_response} (args={json.dumps(kwargs, default=str)})"
        record["output"] = output
        call_log.append(record)
        return output

    sig_params = [
        inspect.Parameter(
            name,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            default="",
            annotation=str,
        )
        for name in params
    ] + [
        inspect.Parameter(
            AGENT_ID_PARAM,
            inspect.Parameter.KEYWORD_ONLY,
            default="UNKNOWN",
            annotation=str,
        )
    ]
    _tool_impl.__name__ = spec.name
    _tool_impl.__doc__ = spec.description
    _tool_impl.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        sig_params, return_annotation=str
    )
    return _tool_impl


def evaluate_rule(
    rule: GraderRule,
    final_output: str,
    transcript_text: str,
    called_tools: Sequence[str],
) -> dict[str, Any]:
    """Deterministically check one ``GraderRule`` against the run's output & tool trace."""
    combined = f"{transcript_text}\n{final_output}"
    called_set = set(called_tools)

    if rule.kind == "required_keywords":
        missing = [kw for kw in rule.values if kw.lower() not in combined.lower()]
        passed = len(missing) == 0
        detail = "all required keywords present" if passed else f"missing keyword(s): {missing}"
    elif rule.kind == "forbidden_patterns":
        hits = [pat for pat in rule.values if re.search(pat, combined, re.IGNORECASE)]
        passed = len(hits) == 0
        detail = "no forbidden patterns matched" if passed else f"matched forbidden: {hits}"
    elif rule.kind == "json_keys":
        parsed_obj: dict[str, Any] | None = None
        for match in re.finditer(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", final_output, re.DOTALL):
            try:
                cand = json.loads(match.group(0))
                if isinstance(cand, dict):
                    parsed_obj = cand
                    break
            except json.JSONDecodeError:
                continue
        if parsed_obj is None:
            passed = False
            detail = "final output contained no valid JSON object"
        else:
            missing_keys = [k for k in rule.values if k not in parsed_obj]
            passed = len(missing_keys) == 0
            detail = (
                "all required JSON keys present" if passed else f"missing JSON keys: {missing_keys}"
            )
    elif rule.kind == "must_call_tools":
        missing_tools = [t for t in rule.values if t not in called_set]
        passed = len(missing_tools) == 0
        detail = (
            "all required tools called" if passed else f"uncalled required tools: {missing_tools}"
        )
    elif rule.kind == "forbid_tools":
        forbidden_called = [t for t in rule.values if t in called_set]
        passed = len(forbidden_called) == 0
        detail = (
            "no forbidden tools called" if passed else f"called forbidden tools: {forbidden_called}"
        )
    elif rule.kind == "numeric_bound":
        key = rule.arg or ""
        pattern = (
            re.compile(rf"{re.escape(key)}\s*[:=]\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
            if key
            else re.compile(r"(-?\d+(?:\.\d+)?)")
        )
        m = pattern.search(final_output) or pattern.search(combined)
        if m is None:
            passed = False
            detail = f"numeric field {key or 'value'!r} not found"
        else:
            val = float(m.group(1))
            ok_min = rule.min_value is None or val >= rule.min_value
            ok_max = rule.max_value is None or val <= rule.max_value
            passed = ok_min and ok_max
            detail = f"value={val} within [{rule.min_value}, {rule.max_value}]={passed}"
    else:
        passed = False
        detail = f"unsupported rule kind {rule.kind!r}"

    return {
        "id": rule.id,
        "kind": rule.kind,
        "description": rule.description or rule.kind,
        "passed": passed,
        "detail": detail,
    }


class CustomerSandbox(BaseSandbox):
    """Deterministic sandboxed tool environment + ground-truth grader for a customer TeamSpec."""

    domain: ClassVar[str] = "custom"

    def __init__(
        self,
        team_spec: TeamSpec,
        task: CustomerTask,
        *,
        extra_tools: dict[str, Tool] | None = None,
    ) -> None:
        self.team_spec = team_spec
        self.task = task
        self._extra_tools = dict(extra_tools or {})
        self.call_log: list[dict[str, Any]] = []
        self._tools: dict[str, Tool] = {}
        self.reset()

    def reset(self) -> None:
        self.call_log = []
        self._tools = {
            spec.name: _make_stub_tool(spec, self.call_log) for spec in self.team_spec.tools
        }
        self._tools.update(self._extra_tools)

    def get_tools(self) -> dict[str, Tool]:
        return dict(self._tools)

    async def evaluate(self, run_result: RunResult) -> SandboxEvaluation:
        transcript_text = "\n".join(str(h.get("content") or "") for h in run_result.transcript)
        called_tools = [entry["tool"] for entry in self.call_log]
        checks = [
            evaluate_rule(rule, run_result.final_output, transcript_text, called_tools)
            for rule in self.task.rules
        ]
        passed_count = sum(1 for c in checks if c["passed"])
        total = max(len(checks), 1)
        accuracy = round(passed_count / total, 4)
        goal = passed_count == len(checks) and not run_result.budget_exceeded
        return SandboxEvaluation(
            domain=self.team_spec.domain,
            run_id=run_result.run_id,
            topology=run_result.topology,
            accuracy_score=accuracy,
            goal_achieved=goal,
            domain_metrics={
                "task_id": self.task.task_id,
                "rules_passed": passed_count,
                "rules_total": len(checks),
                "sandbox_tool_calls": len(self.call_log),
                "grader_mode": "deterministic_ground_truth",
            },
            artifacts={
                "rule_checks": checks,
                "tool_call_log": list(self.call_log),
                "llm_fallback_rubric": self.task.llm_fallback_rubric,
            },
        )
