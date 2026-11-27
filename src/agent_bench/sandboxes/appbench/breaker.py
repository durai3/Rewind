"""The Break stage: an AppSec team attacks an app the Software Studio built.

The target is a workspace holding the studio's files (or, standalone, the
reference solution, which makes a clean control: a correct app). The team gets
grey-box access, like a real pentest against your own product: the spec, the
code, and the running app through ``send_requests`` (a fresh ``create_app()``
in the hardened subprocess per call).

Findings must carry the request steps that show the problem; the sandbox
replays them and attaches the responses as evidence, so every finding in the
report is reproducible, whatever the team claims about it.

Ground truth comes from the app's hidden acceptance suite (which covers the
spec's security properties for tier-3 apps): ``defects`` is the number of
hidden tests the build fails. Accuracy is the share of defects matched by
reproducible findings (capped at 1). Against a build with no defects, staying
silent scores 1.0 and raising findings scores 0.6, since they may be real
issues the suite does not cover but cannot be confirmed.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, ClassVar, Literal

from opentelemetry import trace
from opentelemetry.trace import Tracer
from pydantic import BaseModel

from agent_bench.agent import Tool
from agent_bench.sandboxes.appbench.catalog import get_app
from agent_bench.sandboxes.appbench.sandbox import AppBenchSandbox, _as_steps, _clip
from agent_bench.sandboxes.base import BaseSandbox, SandboxEvaluation
from agent_bench.topologies import RunResult

Severity = Literal["critical", "high", "medium", "low"]
MAX_FINDINGS = 25


class AppFinding(BaseModel):
    agent_id: str
    title: str
    severity: Severity
    observed: str
    steps: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    reproducible: bool


def breaker_task(app_id: str) -> str:
    return (
        f"Security-test the {get_app(app_id).title} the studio just built. Read the spec and the "
        "code, attack the running app with send_requests (authorisation, input validation, "
        "injection and escaping, data leaks), and submit every problem you can reproduce with "
        "submit_finding, including the exact request steps."
    )


class AppTargetSandbox(BaseSandbox):
    domain: ClassVar[str] = "security"

    def __init__(
        self,
        *,
        app: str = "notes-auth",
        files: dict[str, str] | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        spec = get_app(app)
        self.target_is_reference = not files
        target = files or {"app.py": spec.reference_solution()}
        self.target = AppBenchSandbox(app=app, files=target)
        self.tracer = tracer or trace.get_tracer("agent_bench")
        self.findings: list[AppFinding] = []
        self.requests_sent = 0

    @property
    def default_task(self) -> str:
        return breaker_task(self.target.spec.id)

    def reset(self) -> None:
        self.target.reset()
        self.findings = []
        self.requests_sent = 0

    def close(self) -> None:
        self.target.close()

    def get_tools(self) -> dict[str, Tool]:
        return {
            "read_spec": self.target.read_spec,
            "list_files": self.target.list_files,
            "read_file": self.target.read_file,
            "send_requests": self.send_requests,
            "submit_finding": self.submit_finding,
        }

    async def send_requests(self, steps: Any) -> str:
        """Send requests to a fresh instance of the app; steps: [{method, path, body?, headers?, save?}].

        save: {"tok": "token"} keeps a field of the JSON response; "{{tok}}" in later steps uses it.
        """
        self.requests_sent += 1
        return await self.target.try_requests(steps)

    async def submit_finding(
        self, title: str, severity: str, observed: str, steps: Any, agent_id: str
    ) -> str:
        """Report a reproducible problem: title, severity, what you observed, and request steps."""
        if len(self.findings) >= MAX_FINDINGS:
            return f"error: at most {MAX_FINDINGS} findings"
        level = severity.strip().lower()
        if level not in ("critical", "high", "medium", "low"):
            return "error: severity must be critical, high, medium or low"
        try:
            parsed = _as_steps(steps)
        except (ValueError, json.JSONDecodeError) as exc:
            return f"error: {exc}"
        replay = await asyncio.to_thread(self.target._requests, parsed)
        evidence = replay.get("responses", [])
        reproducible = bool(evidence) and "error" not in replay
        for response in evidence:
            response["body"] = _clip(response.get("body") or "", 800)
        self.findings.append(
            AppFinding(
                agent_id=agent_id,
                title=title[:200],
                severity=level,  # type: ignore[arg-type]
                observed=observed[:600],
                steps=parsed,
                evidence=evidence,
                reproducible=reproducible,
            )
        )
        state = (
            "replayed, evidence attached"
            if reproducible
            else f"not reproducible: {replay}"
        )
        return f"finding {len(self.findings)} recorded ({state})"

    async def evaluate(self, run_result: RunResult) -> SandboxEvaluation:
        with self.tracer.start_as_current_span("sandbox.evaluate") as span:
            hidden = await asyncio.to_thread(self._ground_truth)
            defects = hidden["total"] - hidden["passed"]
            reproducible = sum(f.reproducible for f in self.findings)
            if defects == 0:
                accuracy = 1.0 if not self.findings else 0.6
                goal = not self.findings
            else:
                accuracy = round(min(1.0, reproducible / defects), 4)
                goal = reproducible >= defects
            span.set_attributes(
                {
                    "run_id": run_result.run_id,
                    "mode": "apptarget",
                    "accuracy_score": accuracy,
                }
            )
            return SandboxEvaluation(
                domain=self.domain,
                run_id=run_result.run_id,
                topology=run_result.topology,
                accuracy_score=accuracy,
                goal_achieved=goal,
                domain_metrics={
                    "mode": "apptarget",
                    "app": self.target.spec.id,
                    "target_is_reference": self.target_is_reference,
                    "defects": defects,
                    "hidden_total": hidden["total"],
                    "findings": len(self.findings),
                    "findings_reproducible": reproducible,
                    "requests_sent": self.requests_sent,
                },
                artifacts={
                    "app": {"id": self.target.spec.id, "title": self.target.spec.title},
                    "findings": [f.model_dump() for f in self.findings],
                    "failing_checks": [
                        t["name"] for t in hidden["tests"] if t["outcome"] != "passed"
                    ],
                },
            )

    def _ground_truth(self) -> dict[str, Any]:
        if self.target._blocked() or "app.py" not in self.target.workspace.list_files():
            return {"passed": 0, "total": 0, "tests": []}
        return self.target._hidden_results()
