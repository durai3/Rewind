"""Software Engineering sandbox: multi-tier feature construction, auditing, and testing."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Tracer
from pydantic import BaseModel, Field

from agent_bench.agent import TRACER_NAME, Tool
from agent_bench.sandboxes.base import BaseSandbox, SandboxEvaluation
from agent_bench.sandboxes.software.workspace import (
    EXECUTION_RISK_RULES,
    IsolatedCodeWorkspace,
    StaticAuditResult,
    TestRunResult,
    is_test_file,
)
from agent_bench.topologies import RunResult

SPEC_FILE = "SPEC.md"
WEIGHTS = {"compilation": 0.3, "static_audit": 0.2, "unit_tests": 0.5}


class CodeAuditReport(BaseModel):
    files_created: list[str]
    spec_present: bool
    modules: list[str]
    test_files: list[str]
    compilation_rate: float
    static_audit_passed: bool
    static_issues: list[dict[str, Any]] = Field(default_factory=list)
    tests_passed: int
    tests_failed: int
    tests_errored: int
    unit_test_pass_rate: float
    execution_blocked: bool
    timed_out: bool
    raw_pytest_output: str


def _ok(**fields: Any) -> str:
    return json.dumps({"status": "OK", **fields})


def _rejected(message: str) -> str:
    return json.dumps({"status": "REJECTED", "message": message})


class SoftwareSandbox(BaseSandbox):
    """Architect writes a spec, Developer writes modules, Tester writes and runs tests.

    Scoring: ``accuracy_score = 0.3 * compilation_rate + 0.2 * static_audit_passed
    + 0.5 * unit_test_pass_rate``; the static component needs at least one module.
    With ``block_unsafe_execution`` (default) the test suite is not executed
    while any file contains a code-execution sink (eval/exec, unsafe
    deserialization, shell calls); the run then scores zero for tests.
    """

    domain = "software"

    def __init__(
        self,
        *,
        pytest_timeout_seconds: int = 10,
        block_unsafe_execution: bool = True,
        tracer: Tracer | None = None,
    ) -> None:
        self.pytest_timeout_seconds = pytest_timeout_seconds
        self.block_unsafe_execution = block_unsafe_execution
        self.tracer = tracer or trace.get_tracer(TRACER_NAME)
        self.workspace = IsolatedCodeWorkspace()
        self.test_runs: list[TestRunResult] = []

    # -- lifecycle ------------------------------------------------------------ #

    def reset(self) -> None:
        self.workspace.reset()
        self.test_runs = []

    def close(self) -> None:
        self.workspace.cleanup()

    # -- tools exposed to the swarm ------------------------------------------ #

    def get_tools(self) -> dict[str, Tool]:
        return {
            "write_spec": self.write_spec,
            "write_module": self.write_module,
            "write_test_file": self.write_test_file,
            "run_static_audit": self.run_static_audit,
            "run_test_suite": self.run_test_suite,
        }

    def write_spec(self, spec_markdown: str) -> str:
        """Save the feature specification as SPEC.md (Architect)."""
        return self._write(SPEC_FILE, spec_markdown)

    def write_module(self, filename: str, code: str) -> str:
        """Write a Python source module, e.g. 'pricing.py' (Developer)."""
        if not filename.endswith(".py") or is_test_file(filename):
            return _rejected("write_module takes non-test .py files; use write_test_file for tests")
        return self._write(filename, code)

    def write_test_file(self, filename: str, test_code: str) -> str:
        """Write a pytest file named test_*.py (or conftest.py) (Tester)."""
        if not filename.endswith(".py") or not is_test_file(filename):
            return _rejected("test files must be named test_*.py, *_test.py, or conftest.py")
        return self._write(filename, test_code)

    def run_static_audit(self, filename: str) -> str:
        """Check a file's syntax and flag unsafe calls and hardcoded secrets."""
        return self.workspace.run_static_audit(filename).model_dump_json()

    async def run_test_suite(self) -> str:
        """Run pytest over the workspace and return the counts and output."""
        result = await asyncio.to_thread(self._run_tests)
        self.test_runs.append(result)
        return result.model_dump_json()

    # -- scoring ------------------------------------------------------------- #

    def audit_modules(self) -> list[StaticAuditResult]:
        return [
            self.workspace.run_static_audit(f)
            for f in self.workspace.list_files(".py")
            if not is_test_file(f)
        ]

    async def build_report(self) -> CodeAuditReport:
        files = self.workspace.list_files()
        python_files = [f for f in files if f.endswith(".py")]
        audits = self.audit_modules()
        run = await asyncio.to_thread(self._run_tests)
        compiled = sum(a.syntax_valid for a in audits)
        issues = [{"filename": a.filename, **issue} for a in audits for issue in a.issues]
        return CodeAuditReport(
            files_created=files,
            spec_present=SPEC_FILE in files,
            modules=[a.filename for a in audits],
            test_files=[f for f in python_files if is_test_file(f)],
            compilation_rate=round(compiled / len(audits), 4) if audits else 0.0,
            static_audit_passed=not any(i["severity"] == "high" for i in issues),
            static_issues=issues,
            tests_passed=run.passed_count,
            tests_failed=run.failed_count,
            tests_errored=run.error_count,
            unit_test_pass_rate=round(run.pass_rate, 4),
            execution_blocked=run.execution_blocked,
            timed_out=run.timed_out,
            raw_pytest_output=run.output,
        )

    async def evaluate(self, run_result: RunResult) -> SandboxEvaluation:
        with self.tracer.start_as_current_span("sandbox.evaluate") as span:
            report = await self.build_report()
            static_score = report.static_audit_passed and bool(report.modules)
            accuracy = round(
                WEIGHTS["compilation"] * report.compilation_rate
                + WEIGHTS["static_audit"] * static_score
                + WEIGHTS["unit_tests"] * report.unit_test_pass_rate,
                4,
            )
            goal = (
                report.compilation_rate == 1.0
                and static_score
                and report.unit_test_pass_rate == 1.0
            )
            span.set_attributes(
                {
                    "run_id": run_result.run_id,
                    "domain": self.domain,
                    "topology": run_result.topology,
                    "accuracy_score": accuracy,
                    "compilation_rate": report.compilation_rate,
                    "static_audit_passed": report.static_audit_passed,
                    "unit_test_pass_rate": report.unit_test_pass_rate,
                }
            )
            return SandboxEvaluation(
                domain=self.domain,
                run_id=run_result.run_id,
                topology=run_result.topology,
                accuracy_score=accuracy,
                goal_achieved=goal,
                domain_metrics={
                    "files_created": len(report.files_created),
                    "spec_present": report.spec_present,
                    "modules": len(report.modules),
                    "test_files": len(report.test_files),
                    "compilation_rate": report.compilation_rate,
                    "static_audit_passed": report.static_audit_passed,
                    "high_severity_issues": sum(
                        i["severity"] == "high" for i in report.static_issues
                    ),
                    "tests_passed": report.tests_passed,
                    "tests_failed": report.tests_failed,
                    "tests_errored": report.tests_errored,
                    "unit_test_pass_rate": report.unit_test_pass_rate,
                    "execution_blocked": report.execution_blocked,
                    "agent_test_runs": len(self.test_runs),
                },
                artifacts={
                    "code_audit_report": report.model_dump(),
                    "spec": self.workspace.read_file(SPEC_FILE) if report.spec_present else None,
                },
            )

    # -- internals ----------------------------------------------------------- #

    def _write(self, filename: str, content: str) -> str:
        if not isinstance(content, str):
            return _rejected("content must be a string")
        try:
            path = self.workspace.write_file(filename, content)
        except ValueError as exc:
            return _rejected(str(exc))
        relative = path.relative_to(self.workspace.root).as_posix()
        return _ok(path=relative, bytes=len(content.encode("utf-8")))

    def _execution_risks(self) -> list[dict[str, Any]]:
        risks = []
        for filename in self.workspace.list_files(".py"):
            audit = self.workspace.run_static_audit(filename)
            risks += [
                {"filename": filename, **issue}
                for issue in audit.issues
                if issue["rule"] in EXECUTION_RISK_RULES
            ]
        return risks

    def _run_tests(self) -> TestRunResult:
        if self.block_unsafe_execution:
            risks = self._execution_risks()
            if risks:
                lines = [f"{r['filename']}:{r['line']}: {r['message']}" for r in risks]
                return TestRunResult(
                    execution_blocked=True,
                    output="Execution blocked: code-execution sinks found\n" + "\n".join(lines),
                )
        return self.workspace.run_pytest(self.pytest_timeout_seconds)
