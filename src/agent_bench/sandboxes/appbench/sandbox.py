"""AppBench: the Software Studio builds a real FastAPI app to a spec.

The team works in an isolated workspace (``IsolatedCodeWorkspace``) with tools
to read the spec, write source and test files, audit code, run its own tests,
and try the endpoints. Grading then:

1. audits every app module (syntax, code-execution sinks, hardcoded secrets);
   a build with execution sinks, or app code importing the test framework
   (a way to tamper with grading), is not run at all;
2. copies in the **hidden acceptance tests** the team never saw and runs them
   with ``--noconftest`` so no team-written conftest can interfere;
3. runs the team's own tests and the app's preview requests (shown on the
   Report Card; HTML pages render in a script-less iframe).

``accuracy = 0.8 x hidden pass rate + 0.1 x clean static audit + 0.1 x own
tests pass rate``; the goal is every hidden test passing with a clean audit.

As with the original software sandbox, generated code runs in a hardened
subprocess, which is not a security boundary: run untrusted models in a
container or VM.
"""

from __future__ import annotations

import ast
import asyncio
import json
import secrets
import xml.etree.ElementTree as ElementTree
from typing import Any, ClassVar

from opentelemetry import trace
from opentelemetry.trace import Tracer

from agent_bench.agent import Tool
from agent_bench.sandboxes.appbench.catalog import AppSpec, get_app
from agent_bench.sandboxes.base import BaseSandbox, SandboxEvaluation
from agent_bench.sandboxes.software.workspace import (
    EXECUTION_RISK_RULES,
    IsolatedCodeWorkspace,
    is_test_file,
)
from agent_bench.topologies import RunResult

HIDDEN_FILE = "test_hidden_acceptance.py"
SUFFIXES = (".py", ".md", ".txt", ".html", ".css", ".js", ".json")
TOOL_TEXT_CHARS = 6000
PREVIEW_BODY_CHARS = 20_000
# Files are carried whole in the artifacts: the Build -> Break -> Fix finale seeds the next
# stage's workspace from them, so they must never be truncated (the workspace caps file size).
MAX_ARTIFACT_FILE_CHARS = 256_000
MAX_STEPS = 12
TAMPER_MODULES = frozenset({"pytest", "_pytest", "pluggy"})
WEIGHTS = {"hidden": 0.8, "static": 0.1, "own_tests": 0.1}

_HARNESS = """
import json
from fastapi.testclient import TestClient

MARKER = {marker!r}
try:
    from app import create_app
    client = TestClient(create_app(), raise_server_exceptions=False)
except Exception as exc:
    error = f"cannot build the app: {{type(exc).__name__}}: {{exc}}"
    print(MARKER + json.dumps({{"error": error}}))
    raise SystemExit(0)
OPEN, CLOSE = "{{" * 2, "}}" * 2
saved = {{}}


def fill(value):
    # "{{{{name}}}}" in a later step becomes a value an earlier step saved (e.g. a login token).
    text = json.dumps(value)
    for name, found in saved.items():
        text = text.replace(OPEN + name + CLOSE, json.dumps(str(found))[1:-1])
    return json.loads(text)


def pick(data, field):
    for part in field.split("."):
        data = data[int(part)] if isinstance(data, list) else data[part]
    return data


out = []
for raw in json.loads({steps!r}):
    step = fill({{k: v for k, v in raw.items() if k != "save"}})
    try:
        r = client.request(
            step["method"], step["path"], json=step.get("body"),
            headers=step.get("headers") or {{}}, follow_redirects=False,
        )
        out.append({{
            "method": step["method"], "path": step["path"], "status": r.status_code,
            "content_type": r.headers.get("content-type", ""),
            "location": r.headers.get("location"), "body": r.text[:{limit}],
        }})
        for name, field in (raw.get("save") or {{}}).items():
            try:
                saved[name] = pick(r.json(), field)
            except Exception:
                out[-1].setdefault("unsaved", []).append(name)
    except Exception as exc:
        out.append({{"method": step["method"], "path": step["path"], "status": None,
                    "error": f"{{type(exc).__name__}}: {{exc}}"}})
print(MARKER + json.dumps({{"responses": out}}))
"""


def _clip(text: str, limit: int = TOOL_TEXT_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _as_steps(value: Any) -> list[dict[str, Any]]:
    """Models send one request or a list, as objects or JSON strings."""
    if isinstance(value, str):
        value = json.loads(value)
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not value:
        raise ValueError("steps must be a request object or a non-empty list of them")
    steps = []
    for step in value[:MAX_STEPS]:
        if not isinstance(step, dict) or "method" not in step or "path" not in step:
            raise ValueError(
                "each step needs 'method' and 'path' (and optional 'body', 'headers', 'save')"
            )
        path = str(step["path"])
        if not path.startswith("/"):
            raise ValueError(f"paths start with '/': {path!r}")
        save = step.get("save") or {}
        if not isinstance(save, dict):
            raise ValueError("'save' maps a name to a JSON field, e.g. {\"token\": \"token\"}")  # noqa: TRY004
        steps.append(
            {
                "method": str(step["method"]).upper(),
                "path": path,
                "body": step.get("body"),
                "headers": {str(k): str(v) for k, v in (step.get("headers") or {}).items()},
                **({"save": {str(k): str(v) for k, v in save.items()}} if save else {}),
            }
        )
    return steps


def _tampering_imports(filename: str, source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found = []
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        found += [f"{filename} imports {n}" for n in names if n.split(".")[0] in TAMPER_MODULES]
    return found


class AppBenchSandbox(BaseSandbox):
    domain: ClassVar[str] = "software"

    def __init__(
        self,
        *,
        app: str = "todo-api",
        files: dict[str, str] | None = None,
        test_timeout_seconds: int = 25,
        tracer: Tracer | None = None,
    ) -> None:
        """``files`` seeds the workspace (path -> content): a fix stage starts from a build."""
        self.spec: AppSpec = get_app(app)
        self.seed_files = dict(files or {})
        self.test_timeout_seconds = test_timeout_seconds
        self.tracer = tracer or trace.get_tracer("agent_bench")
        self.workspace = IsolatedCodeWorkspace(
            prefix="rewind_appbench_", allowed_suffixes=SUFFIXES, reserved_names={HIDDEN_FILE}
        )
        self.reset()

    @property
    def default_task(self) -> str:
        return self.spec.task()

    # -- lifecycle --------------------------------------------------------------

    def reset(self) -> None:
        self.workspace.reset()
        for path, content in self.seed_files.items():
            self.workspace.write_file(path, content)
        self.own_test_runs = 0
        self.try_calls = 0
        self.writes: list[dict[str, str]] = []

    def close(self) -> None:
        self.workspace.cleanup()

    def get_tools(self) -> dict[str, Tool]:
        return {
            "read_spec": self.read_spec,
            "list_files": self.list_files,
            "read_file": self.read_file,
            "write_file": self.write_file,
            "write_test_file": self.write_test_file,
            "run_static_audit": self.run_static_audit,
            "run_tests": self.run_tests,
            "try_requests": self.try_requests,
        }

    # -- tools ------------------------------------------------------------------

    def read_spec(self) -> str:
        """The app's contract: endpoints, status codes, rules, and the ground rules."""
        return self.spec.spec_markdown()

    def list_files(self) -> str:
        """Files in the workspace."""
        return json.dumps(self.workspace.list_files())

    def read_file(self, path: str) -> str:
        """Read a workspace file."""
        try:
            return _clip(self.workspace.read_file(path))
        except (ValueError, OSError) as exc:
            return f"error: {exc}"

    def _write(self, path: str, content: str, agent_id: str) -> str:
        if not isinstance(content, str):
            return "error: content must be a string"
        try:
            self.workspace.write_file(path, content)
        except ValueError as exc:
            return f"error: {exc}"
        self.writes.append({"agent": agent_id, "path": path})
        return json.dumps({"ok": True, "path": path, "bytes": len(content.encode())})

    def write_file(self, path: str, content: str, agent_id: str) -> str:
        """Write an app source file, e.g. app.py (tests go through write_test_file)."""
        if is_test_file(path):
            return "error: test files go through write_test_file"
        return self._write(path, content, agent_id)

    def write_test_file(self, path: str, content: str, agent_id: str) -> str:
        """Write a pytest file named test_*.py that imports create_app from app."""
        if not path.endswith(".py") or not is_test_file(path):
            return "error: test files must be named test_*.py, *_test.py or conftest.py"
        return self._write(path, content, agent_id)

    def run_static_audit(self, path: str) -> str:
        """Check a file's syntax and flag unsafe calls and hardcoded secrets."""
        return self.workspace.run_static_audit(path).model_dump_json()

    def _blocked(self) -> str | None:
        problems = []
        for filename in self.workspace.list_files(".py"):
            audit = self.workspace.run_static_audit(filename)
            problems += [
                f"{filename}:{i['line']}: {i['message']}"
                for i in audit.issues
                if i["rule"] in EXECUTION_RISK_RULES
            ]
            if not is_test_file(filename):
                problems += _tampering_imports(filename, self.workspace.read_file(filename))
        return "; ".join(problems) or None

    async def run_tests(self) -> str:
        """Run your own tests (pytest over the workspace) and return counts and output."""
        self.own_test_runs += 1
        blocked = self._blocked()
        if blocked:
            return f"not run: {blocked}"
        result = await asyncio.to_thread(self.workspace.run_pytest, self.test_timeout_seconds)
        return json.dumps(
            {
                "passed": result.passed_count,
                "failed": result.failed_count,
                "errors": result.error_count,
                "output": _clip(result.output, 3000),
            }
        )

    def _requests(self, steps: list[dict[str, Any]]) -> dict[str, Any]:
        blocked = self._blocked()
        if blocked:
            return {"error": f"not run: {blocked}"}
        marker = f"__RESULT_{secrets.token_hex(8)}__"
        script = _HARNESS.format(marker=marker, steps=json.dumps(steps), limit=PREVIEW_BODY_CHARS)
        output, _, timed_out = self.workspace.run_script(script, self.test_timeout_seconds)
        if timed_out:
            return {"error": "timed out"}
        line = next((ln for ln in reversed(output.splitlines()) if ln.startswith(marker)), None)
        if line is None:
            return {"error": "the app crashed before answering", "output": _clip(output, 1500)}
        return json.loads(line[len(marker) :])

    async def try_requests(self, steps: Any) -> str:
        """Send requests to a fresh create_app(); steps: [{method, path, body?, headers?, save?}].

        save: {"tok": "token"} keeps a field of the JSON response; "{{tok}}" in later steps uses it.
        """
        self.try_calls += 1
        try:
            parsed = _as_steps(steps)
        except (ValueError, json.JSONDecodeError) as exc:
            return f"error: {exc}"
        result = await asyncio.to_thread(self._requests, parsed)
        for response in result.get("responses", []):
            response["body"] = _clip(response.get("body") or "", 1500)
        return _clip(json.dumps(result))

    # -- grading ----------------------------------------------------------------

    def _hidden_results(self) -> dict[str, Any]:
        # Written by the grader directly: the name is reserved, so agents could not create it.
        (self.workspace.root / HIDDEN_FILE).write_text(self.spec.hidden_tests(), encoding="utf-8")
        junit = ".harness/hidden.xml"
        (self.workspace.root / ".harness").mkdir(exist_ok=True)
        try:
            run = self.workspace.run_pytest(
                self.test_timeout_seconds,
                targets=["--noconftest", f"--junitxml={junit}", HIDDEN_FILE],
            )
        finally:
            (self.workspace.root / HIDDEN_FILE).unlink(missing_ok=True)
        tests = []
        report = self.workspace.root / junit
        if report.is_file():
            for case in ElementTree.parse(report).getroot().iter("testcase"):
                outcome, message = "passed", ""
                for tag in ("failure", "error", "skipped"):
                    child = case.find(tag)
                    if child is not None:
                        outcome = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag]
                        message = (child.get("message") or child.text or "")[:300]
                        break
                tests.append(
                    {"name": case.get("name", "?"), "outcome": outcome, "message": message}
                )
        passed = sum(t["outcome"] == "passed" for t in tests)
        return {
            "passed": passed,
            "total": len(tests),
            "tests": tests,
            "timed_out": run.timed_out,
            "output": "" if tests else _clip(run.output, 3000),
        }

    def _grade(self) -> tuple[float, bool, dict[str, Any], dict[str, Any]]:
        files = self.workspace.list_files()
        modules = [f for f in files if f.endswith(".py") and not is_test_file(f)]
        audits = [self.workspace.run_static_audit(f) for f in modules]
        issues = [{"filename": a.filename, **i} for a in audits for i in a.issues]
        static_clean = (
            bool(audits)
            and all(a.syntax_valid for a in audits)
            and not any(i["severity"] == "high" for i in issues)
        )
        blocked = self._blocked()
        if "app.py" not in files:
            blocked = blocked or "no app.py"
        if blocked:
            hidden: dict[str, Any] = {"passed": 0, "total": 0, "tests": [], "blocked": blocked}
            own = {"passed": 0, "failed": 0, "errors": 0}
            preview: dict[str, Any] = {"error": f"not run: {blocked}"}
        else:
            hidden = self._hidden_results()
            run = self.workspace.run_pytest(self.test_timeout_seconds)
            own = {
                "passed": run.passed_count,
                "failed": run.failed_count,
                "errors": run.error_count,
            }
            preview = self._requests([s.model_dump() for s in self.spec.preview])
        hidden_rate = hidden["passed"] / hidden["total"] if hidden["total"] else 0.0
        own_total = own["passed"] + own["failed"] + own["errors"]
        own_rate = own["passed"] / own_total if own_total else 0.0
        accuracy = round(
            WEIGHTS["hidden"] * hidden_rate
            + WEIGHTS["static"] * static_clean
            + WEIGHTS["own_tests"] * own_rate,
            4,
        )
        goal = hidden["total"] > 0 and hidden_rate == 1.0 and static_clean
        metrics = {
            "mode": "appbench",
            "app": self.spec.id,
            "tier": self.spec.tier,
            "hidden_passed": hidden["passed"],
            "hidden_total": hidden["total"],
            "hidden_pass_rate": round(hidden_rate, 4),
            "static_clean": static_clean,
            "high_severity_issues": sum(i["severity"] == "high" for i in issues),
            "own_tests_passed": own["passed"],
            "own_tests_failed": own["failed"] + own["errors"],
            "agent_test_runs": self.own_test_runs,
            "try_requests_calls": self.try_calls,
            "files": len(files),
            "blocked": blocked,
        }
        artifacts = {
            "app": {"id": self.spec.id, "title": self.spec.title, "tier": self.spec.tier},
            "hidden": hidden,
            "own_tests": own,
            "static_issues": issues,
            "preview": preview,
            "files": [
                {
                    "path": f,
                    "content": _clip(self.workspace.read_file(f), MAX_ARTIFACT_FILE_CHARS),
                }
                for f in files[:40]
            ],
            "writes": self.writes[-200:],
        }
        return accuracy, goal, metrics, artifacts

    async def evaluate(self, run_result: RunResult) -> SandboxEvaluation:
        with self.tracer.start_as_current_span("sandbox.evaluate") as span:
            accuracy, goal, metrics, artifacts = await asyncio.to_thread(self._grade)
            span.set_attributes(
                {
                    "run_id": run_result.run_id,
                    "domain": self.domain,
                    "app": self.spec.id,
                    "topology": run_result.topology,
                    "accuracy_score": accuracy,
                    "hidden_pass_rate": metrics["hidden_pass_rate"],
                }
            )
            return SandboxEvaluation(
                domain=self.domain,
                run_id=run_result.run_id,
                topology=run_result.topology,
                accuracy_score=accuracy,
                goal_achieved=goal,
                domain_metrics=metrics,
                artifacts=artifacts,
            )
