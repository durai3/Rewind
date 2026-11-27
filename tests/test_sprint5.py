"""Sprint 5 tests: isolated code workspace, static audit, pytest execution, SWE sandbox."""

from __future__ import annotations

import json
import os
import sqlite3
import textwrap
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider

from agent_bench import (
    AgentFactory,
    MockLLMProvider,
    RunResult,
    SkillRegistry,
    SwarmAgent,
    TopologyFactory,
    init_telemetry,
    load_config,
)
from agent_bench.config import FrameworkConfig
from agent_bench.sandboxes import BaseSandbox, SandboxEvaluation, SoftwareSandbox
from agent_bench.sandboxes.software import (
    CodeAuditReport,
    IsolatedCodeWorkspace,
    audit_source,
    parse_pytest_summary,
)

ROOT = Path(__file__).resolve().parents[1]
SOFTWARE_CONFIG = ROOT / "configs" / "software_poc.json"
SKILLS_DIR = ROOT / "skills"

SPEC = "# Pricing\n\n## Interface\n`apply_discount(price: float, percent: float) -> float`\n"
MODULE = textwrap.dedent(
    '''
    """Pricing helpers."""


    def apply_discount(price: float, percent: float) -> float:
        """Return price reduced by percent, rounded to cents."""
        if price < 0 or not 0 <= percent <= 100:
            raise ValueError("price must be >= 0 and percent within [0, 100]")
        return round(price * (1 - percent / 100), 2)
    '''
).lstrip()
TESTS = textwrap.dedent(
    """
    import pytest

    from pricing import apply_discount


    def test_happy_path():
        assert apply_discount(100, 15) == 85.0


    @pytest.mark.parametrize("percent", [-1, 101])
    def test_rejects_out_of_range_percent(percent):
        with pytest.raises(ValueError):
            apply_discount(10, percent)


    def test_zero_price():
        assert apply_discount(0, 50) == 0
    """
).lstrip()


def tool_call(tool: str, **args: Any) -> str:
    return "TOOL_CALL " + json.dumps({"tool": tool, "args": args})


# Every agent gets this reply; each one runs only the tools it was assigned.
SWE_SCRIPT = "\n".join(
    [
        "Feature work for the pricing module.",
        tool_call("write_spec", spec_markdown=SPEC),
        tool_call("write_module", filename="pricing.py", code=MODULE),
        tool_call("run_static_audit", filename="pricing.py"),
        tool_call("write_test_file", filename="test_pricing.py", test_code=TESTS),
        tool_call("run_test_suite"),
    ]
)


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def workspace() -> Iterator[IsolatedCodeWorkspace]:
    with IsolatedCodeWorkspace() as ws:
        yield ws


@pytest.fixture
def sandbox() -> Iterator[SoftwareSandbox]:
    box = SoftwareSandbox()
    yield box
    box.close()


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "telemetry.db"


@pytest.fixture
def tracer_provider(db_path: Path) -> Iterator[TracerProvider]:
    provider = init_telemetry(db_path)
    yield provider
    provider.shutdown()


def fetch_spans(db_path: Path, name: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM spans WHERE name = ? ORDER BY start_time_ns", (name,))
        return [dict(row) | {"attributes": json.loads(row["attributes_json"])} for row in rows]


def run_stub(run_id: str = "run-s", topology: str = "chain") -> RunResult:
    return RunResult(
        run_id=run_id,
        topology=topology,  # type: ignore[arg-type]
        routing_mode="llm",
        final_output="",
        total_hops=0,
        total_prompt_tokens=0,
        total_completion_tokens=0,
        total_tokens=0,
        duration_ms=0.0,
        converged=True,
    )


def build_team(
    sandbox: SoftwareSandbox, tracer_provider: TracerProvider | None = None
) -> tuple[FrameworkConfig, dict[str, SwarmAgent]]:
    config = load_config(SOFTWARE_CONFIG)
    agents = AgentFactory(
        config,
        SkillRegistry(SKILLS_DIR),
        sandbox.get_tools(),
        llm_provider=MockLLMProvider(responses=[SWE_SCRIPT], simulated_latency_ms=0),
        tracer_provider=tracer_provider,
    ).build()
    return config, agents


def rules(source: str) -> list[str]:
    return [issue["rule"] for issue in audit_source("snippet.py", source).issues]


# --------------------------------------------------------------------------- #
# 1. Software profile & agents
# --------------------------------------------------------------------------- #


def test_software_config_builds_engineering_team(sandbox: SoftwareSandbox) -> None:
    config, agents = build_team(sandbox)
    assert config.active_domain_poc == "software_engineering"
    assert list(agents) == ["AGT-SWE-ARCHITECT", "AGT-SWE-DEVELOPER", "AGT-SWE-TESTER"]

    skills = SkillRegistry(SKILLS_DIR)
    architecture, auditing = skills.load("clean_api_architecture"), skills.load("pytest_fuzz_auditing")
    architect, developer, tester = agents.values()
    assert set(architect.tools) == {"write_spec"}
    assert set(developer.tools) == {"write_module", "run_static_audit"}
    assert set(tester.tools) == {"write_test_file", "run_static_audit", "run_test_suite"}
    assert architecture in architect.system_prompt and architecture in developer.system_prompt
    assert auditing in tester.system_prompt and auditing not in developer.system_prompt
    assert "- write_module(filename: str, code: str) -> str" in developer.system_prompt
    assert "- run_test_suite() -> str: Run pytest" in tester.system_prompt


def test_sandbox_satisfies_shared_contract(sandbox: SoftwareSandbox) -> None:
    assert isinstance(sandbox, BaseSandbox) and sandbox.domain == "software"
    assert set(sandbox.get_tools()) == {
        "write_spec",
        "write_module",
        "write_test_file",
        "run_static_audit",
        "run_test_suite",
    }


# --------------------------------------------------------------------------- #
# 2. Workspace file confinement
# --------------------------------------------------------------------------- #


def test_write_file_stays_inside_the_workspace(workspace: IsolatedCodeWorkspace) -> None:
    flat = workspace.write_file("pricing.py", MODULE)
    nested = workspace.write_file("pkg/util.py", "X = 1\n")
    assert flat == workspace.root / "pricing.py" and flat.read_text() == MODULE
    assert nested.is_relative_to(workspace.root)
    assert workspace.list_files() == ["pkg/util.py", "pricing.py"]  # hidden config excluded
    assert workspace.list_files(".py") == ["pkg/util.py", "pricing.py"]


@pytest.mark.parametrize(
    "filename",
    [
        "../escape.py",
        "/etc/evil.py",
        "pkg/../../escape.py",
        ".hidden.py",
        "a\\b.py",
        "",
        "nul\0.py",
        "run.sh",
        "pytest.ini",
        "sitecustomize.py",
    ],
)
def test_write_file_rejects_unsafe_names(workspace: IsolatedCodeWorkspace, filename: str) -> None:
    before = sorted(p.name for p in workspace.root.iterdir())
    with pytest.raises(ValueError):
        workspace.write_file(filename, "x = 1\n")
    assert sorted(p.name for p in workspace.root.iterdir()) == before


def test_write_file_rejects_symlink_escapes(
    workspace: IsolatedCodeWorkspace, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, workspace.root / "link")
    with pytest.raises(ValueError, match="outside the workspace"):
        workspace.write_file("link/payload.py", "x = 1\n")
    assert list(outside.iterdir()) == []


def test_write_file_enforces_size_limit(workspace: IsolatedCodeWorkspace) -> None:
    with pytest.raises(ValueError, match="exceeds"):
        workspace.write_file("big.py", "#" * 300_000)


# --------------------------------------------------------------------------- #
# 3. AST static audit
# --------------------------------------------------------------------------- #


def test_static_audit_catches_syntax_errors(workspace: IsolatedCodeWorkspace) -> None:
    workspace.write_file("broken.py", "def broken(:\n    return 1\n")
    result = workspace.run_static_audit("broken.py")
    assert (result.syntax_valid, result.passed) == (False, False)
    [issue] = result.issues
    assert issue["rule"] == "syntax_error" and issue["severity"] == "high" and issue["line"] == 1


def test_static_audit_flags_eval_and_shell_true(workspace: IsolatedCodeWorkspace) -> None:
    workspace.write_file(
        "unsafe.py",
        "import subprocess\n\n"
        "def run(expr, cmd):\n"
        "    value = eval(expr)\n"
        "    subprocess.run(cmd, shell=True)\n"
        "    return value\n",
    )
    result = workspace.run_static_audit("unsafe.py")
    assert result.syntax_valid and not result.passed
    assert [(i["rule"], i["line"]) for i in result.issues] == [
        ("dynamic_code_execution", 4),
        ("shell_injection", 5),
    ]
    assert len(result.high_severity) == 2


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("exec('x = 1')", ["dynamic_code_execution"]),
        ("import builtins\nbuiltins.eval('1')", ["dynamic_code_execution"]),
        ("import pickle\npickle.loads(b'')", ["unsafe_deserialization"]),
        ("import pickle as pk\npk.loads(b'')", ["unsafe_deserialization"]),
        ("from pickle import loads as l\nl(b'')", ["unsafe_deserialization"]),
        ("import marshal\nmarshal.loads(b'')", ["unsafe_deserialization"]),
        ("from subprocess import run as r\nr('ls', shell=True)", ["shell_injection"]),
        ("import subprocess as sp\nsp.Popen('ls', shell=1)", ["shell_injection"]),
        ("import subprocess\nsubprocess.check_output('ls', shell=flag)", ["shell_injection"]),
        ("import subprocess\nsubprocess.getoutput('ls')", ["shell_injection"]),
        ("import os\nos.system('ls')", ["shell_injection"]),
        ("API_KEY = 'sk-live-0123456789'", ["hardcoded_secret"]),
        ("db_password: str = 'hunter2hunter2'", ["hardcoded_secret"]),
        ("class C:\n    def f(self):\n        self.auth_token = 'abcdefghij'", ["hardcoded_secret"]),
    ],
)
def test_static_audit_detects_unsafe_idioms(source: str, expected: list[str]) -> None:
    assert rules(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\nsubprocess.run(['ls', '-l'])",
        "import subprocess\nsubprocess.run('ls', shell=False)",
        "import json\njson.loads('{}')",
        "API_KEY = ''",
        "TOKEN_LIMIT = 'short'",
        "import os\nAPI_KEY = os.environ['API_KEY']",
        "def evaluate(x):\n    return x",
    ],
)
def test_static_audit_passes_safe_code(source: str) -> None:
    result = audit_source("safe.py", source)
    assert result.passed and result.issues == []


def test_static_audit_of_missing_file_fails_cleanly(workspace: IsolatedCodeWorkspace) -> None:
    result = workspace.run_static_audit("ghost.py")
    assert not result.passed and result.issues[0]["rule"] == "unreadable"
    assert not workspace.run_static_audit("../etc/passwd.py").passed


# --------------------------------------------------------------------------- #
# 4. Pytest execution
# --------------------------------------------------------------------------- #


def test_run_pytest_reports_real_pass_and_fail_counts(workspace: IsolatedCodeWorkspace) -> None:
    workspace.write_file("pricing.py", MODULE)
    workspace.write_file("test_pricing.py", TESTS)
    workspace.write_file(
        "test_wrong.py",
        "from pricing import apply_discount\n\n"
        "def test_wrong_rounding():\n    assert apply_discount(10, 10) == 1\n",
    )
    result = workspace.run_pytest()

    assert (result.passed_count, result.failed_count, result.error_count) == (4, 1, 0)
    assert result.exit_code == 1 and not result.timed_out
    assert result.pass_rate == pytest.approx(0.8)
    assert "FAILED test_wrong.py::test_wrong_rounding" in result.output
    assert workspace.list_files() == ["pricing.py", "test_pricing.py", "test_wrong.py"]


def test_run_pytest_counts_collection_errors(workspace: IsolatedCodeWorkspace) -> None:
    workspace.write_file("test_broken.py", "def test_x(:\n    pass\n")
    result = workspace.run_pytest()
    assert (result.passed_count, result.error_count, result.exit_code) == (0, 1, 2)
    assert result.pass_rate == 0.0


def test_run_pytest_with_no_tests(workspace: IsolatedCodeWorkspace) -> None:
    workspace.write_file("pricing.py", MODULE)
    result = workspace.run_pytest()
    assert result.total == 0 and result.exit_code == 5 and result.pass_rate == 0.0


def test_run_pytest_timeout_kills_the_process(workspace: IsolatedCodeWorkspace) -> None:
    workspace.write_file("test_hang.py", "def test_hang():\n    while True:\n        pass\n")
    start = time.perf_counter()
    result = workspace.run_pytest(timeout_seconds=1)

    assert result.timed_out and result.total == 0
    assert result.exit_code is not None and result.exit_code != 0
    assert time.perf_counter() - start < 6
    assert "timed out after 1s" in result.output


def test_run_pytest_subprocess_is_isolated(
    workspace: IsolatedCodeWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_BENCH_HOST_SECRET", "do-not-leak")
    workspace.write_file(
        "test_env.py",
        "import os\nimport sys\nfrom pathlib import Path\n\n"
        "def test_isolation():\n"
        "    assert 'AGENT_BENCH_HOST_SECRET' not in os.environ\n"
        "    assert Path(os.environ['HOME']) == Path.cwd()\n"
        "    assert Path(os.environ['TMPDIR']).parent == Path.cwd()\n"
        "    assert sys.flags.isolated == 1\n",
    )
    result = workspace.run_pytest()
    assert result.passed_count == 1, result.output
    hidden = {p.name for p in workspace.root.iterdir()}
    assert "__pycache__" not in hidden and ".pytest_cache" not in hidden


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("1 failed, 2 passed in 0.01s", (2, 1, 0, 0)),
        ("== 3 passed, 1 skipped, 2 warnings in 1.20s ==", (3, 0, 0, 1)),
        ("Interrupted: 1 error during collection\n1 error in 0.11s", (0, 0, 1, 0)),
        ("2 passed, 1 error in 0.40s (0:00:00)", (2, 0, 1, 0)),
        ("no tests ran in 0.01s", (0, 0, 0, 0)),
        ("garbage", (0, 0, 0, 0)),
    ],
)
def test_parse_pytest_summary(output: str, expected: tuple[int, int, int, int]) -> None:
    counts = parse_pytest_summary(output)
    assert (counts["passed"], counts["failed"], counts["errors"], counts["skipped"]) == expected


# --------------------------------------------------------------------------- #
# 5. SoftwareSandbox tools & scoring
# --------------------------------------------------------------------------- #


def test_tools_enforce_roles_and_report_json(sandbox: SoftwareSandbox) -> None:
    assert json.loads(sandbox.write_spec(SPEC)) == {
        "status": "OK",
        "path": "SPEC.md",
        "bytes": len(SPEC),
    }
    assert json.loads(sandbox.write_module("pricing.py", MODULE))["status"] == "OK"
    assert json.loads(sandbox.write_module("test_sneaky.py", "x = 1"))["status"] == "REJECTED"
    assert json.loads(sandbox.write_module("notes.md", "x"))["status"] == "REJECTED"
    assert json.loads(sandbox.write_test_file("pricing_helpers.py", TESTS))["status"] == "REJECTED"
    assert json.loads(sandbox.write_test_file("test_pricing.py", TESTS))["status"] == "OK"
    escape = json.loads(sandbox.write_module("../escape.py", "x = 1"))
    assert escape["status"] == "REJECTED" and "must not start with '.'" in escape["message"]
    audit = json.loads(sandbox.run_static_audit("pricing.py"))
    assert audit["passed"] and audit["syntax_valid"]


async def test_agent_run_test_suite_tool_executes_pytest(sandbox: SoftwareSandbox) -> None:
    sandbox.write_module("pricing.py", MODULE)
    sandbox.write_test_file("test_pricing.py", TESTS)
    result = json.loads(await sandbox.run_test_suite())
    assert result["passed_count"] == 4 and result["failed_count"] == 0
    assert len(sandbox.test_runs) == 1


async def test_evaluate_scores_a_clean_feature(sandbox: SoftwareSandbox) -> None:
    sandbox.write_spec(SPEC)
    sandbox.write_module("pricing.py", MODULE)
    sandbox.write_test_file("test_pricing.py", TESTS)

    evaluation = await sandbox.evaluate(run_stub("run-ok"))

    report = CodeAuditReport.model_validate(evaluation.artifacts["code_audit_report"])
    assert report.files_created == ["SPEC.md", "pricing.py", "test_pricing.py"]
    assert (report.modules, report.test_files) == (["pricing.py"], ["test_pricing.py"])
    assert report.compilation_rate == 1.0 and report.static_audit_passed
    assert (report.tests_passed, report.tests_failed, report.unit_test_pass_rate) == (4, 0, 1.0)
    assert "4 passed" in report.raw_pytest_output
    assert evaluation.accuracy_score == 1.0 and evaluation.goal_achieved
    assert evaluation.artifacts["spec"] == SPEC
    assert evaluation.domain_metrics["spec_present"] is True


async def test_evaluate_scores_partial_work(sandbox: SoftwareSandbox) -> None:
    sandbox.write_module("pricing.py", MODULE)
    sandbox.write_module("broken.py", "def broken(:\n")
    sandbox.write_test_file("test_pricing.py", TESTS)
    sandbox.write_test_file(
        "test_wrong.py",
        "from pricing import apply_discount\n\ndef test_wrong():\n    assert apply_discount(1, 0) == 2\n",
    )
    evaluation = await sandbox.evaluate(run_stub())

    metrics = evaluation.domain_metrics
    assert metrics["compilation_rate"] == 0.5
    assert metrics["static_audit_passed"] is False  # the syntax error is high severity
    assert (metrics["tests_passed"], metrics["tests_failed"]) == (4, 1)
    assert evaluation.accuracy_score == pytest.approx(0.3 * 0.5 + 0.5 * 0.8, abs=1e-4)
    assert not evaluation.goal_achieved


async def test_unsafe_code_blocks_test_execution(sandbox: SoftwareSandbox) -> None:
    sandbox.write_module("calc.py", "def calc(expr):\n    return eval(expr)\n")
    sandbox.write_test_file(
        "test_calc.py", "from calc import calc\n\ndef test_calc():\n    assert calc('1 + 1') == 2\n"
    )
    evaluation = await sandbox.evaluate(run_stub())

    report = evaluation.artifacts["code_audit_report"]
    assert report["execution_blocked"] is True and report["tests_passed"] == 0
    assert "calc.py:2: eval() executes arbitrary code" in report["raw_pytest_output"]
    assert report["static_issues"][0]["filename"] == "calc.py"
    assert evaluation.accuracy_score == pytest.approx(0.3)  # compiles, nothing else

    permissive = SoftwareSandbox(block_unsafe_execution=False)
    try:
        permissive.write_module("calc.py", "def calc(expr):\n    return eval(expr)\n")
        permissive.write_test_file(
            "test_calc.py", "from calc import calc\n\ndef test_calc():\n    assert calc('1 + 1') == 2\n"
        )
        result = json.loads(await permissive.run_test_suite())
        assert result["passed_count"] == 1 and not result["execution_blocked"]
    finally:
        permissive.close()


async def test_hardcoded_secret_fails_audit_but_still_runs_tests(sandbox: SoftwareSandbox) -> None:
    sandbox.write_module("config.py", "API_KEY = 'sk-live-0123456789'\n\ndef key():\n    return API_KEY\n")
    sandbox.write_test_file(
        "test_config.py", "from config import key\n\ndef test_key():\n    assert key()\n"
    )
    evaluation = await sandbox.evaluate(run_stub())
    metrics = evaluation.domain_metrics
    assert metrics["static_audit_passed"] is False and metrics["high_severity_issues"] == 1
    assert metrics["execution_blocked"] is False and metrics["unit_test_pass_rate"] == 1.0
    assert evaluation.accuracy_score == pytest.approx(0.8)


async def test_empty_workspace_scores_zero(sandbox: SoftwareSandbox) -> None:
    evaluation = await sandbox.evaluate(run_stub())
    assert evaluation.accuracy_score == 0.0 and not evaluation.goal_achieved
    assert evaluation.domain_metrics["files_created"] == 0
    assert evaluation.artifacts["spec"] is None


# --------------------------------------------------------------------------- #
# 6. Reset isolation
# --------------------------------------------------------------------------- #


async def test_reset_deletes_prior_files_for_isolated_runs(sandbox: SoftwareSandbox) -> None:
    sandbox.write_module("pricing.py", MODULE)
    sandbox.write_test_file("test_pricing.py", TESTS)
    await sandbox.run_test_suite()
    old_root = sandbox.workspace.root
    first = await sandbox.evaluate(run_stub("first"))
    assert first.domain_metrics["tests_passed"] == 4

    sandbox.reset()

    assert not old_root.exists()
    assert sandbox.workspace.root != old_root and sandbox.workspace.list_files() == []
    assert sandbox.test_runs == []
    second = await sandbox.evaluate(run_stub("second"))
    assert second.domain_metrics["files_created"] == 0 and second.domain_metrics["tests_passed"] == 0


def test_close_removes_the_workspace() -> None:
    box = SoftwareSandbox()
    root = box.workspace.root
    box.close()
    assert not root.exists()
    with pytest.raises(RuntimeError, match="cleaned up"):
        _ = box.workspace.root


# --------------------------------------------------------------------------- #
# 7. End-to-end: engineering team topologies
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("topology", "routing_mode", "spec_written"),
    [
        ("chain", "llm", True),
        ("tree", "llm", True),
        # The Architect sits in the commander slot, which deterministic routing
        # replaces with zero-token Python, so no spec gets written.
        ("star", "deterministic", False),
    ],
)
async def test_software_team_end_to_end(
    topology: str,
    routing_mode: str,
    spec_written: bool,
    sandbox: SoftwareSandbox,
    tracer_provider: TracerProvider,
    db_path: Path,
) -> None:
    sandbox.tracer = tracer_provider.get_tracer("sandbox")
    config, agents = build_team(sandbox, tracer_provider)

    topo = TopologyFactory.create(topology, agents, config, routing_mode)  # type: ignore[arg-type]
    result = await topo.run("Build a pricing module with apply_discount and full tests.")
    evaluation = await sandbox.evaluate(result)

    assert isinstance(evaluation, SandboxEvaluation)
    assert (evaluation.run_id, evaluation.topology) == (result.run_id, topology)
    report = CodeAuditReport.model_validate(evaluation.artifacts["code_audit_report"])
    assert report.spec_present is spec_written
    assert report.files_created == ["SPEC.md"] * spec_written + ["pricing.py", "test_pricing.py"]
    assert report.compilation_rate == 1.0 and report.static_audit_passed
    assert report.unit_test_pass_rate == 1.0 and report.tests_passed == 4
    assert evaluation.accuracy_score == 1.0 and evaluation.goal_achieved
    assert evaluation.domain_metrics["agent_test_runs"] >= 1
    assert json.loads(sandbox.test_runs[0].model_dump_json())["passed_count"] == 4

    [root] = fetch_spans(db_path, "topology.run")
    acts = fetch_spans(db_path, "agent.act")
    assert acts and all(a["parent_span_id"] == root["span_id"] for a in acts)
    tool_spans = fetch_spans(db_path, "tool.call")
    act_ids = {a["span_id"] for a in acts}
    assert all(t["parent_span_id"] in act_ids for t in tool_spans)
    ok_tools = {t["attributes"]["tool_name"] for t in tool_spans if t["attributes"]["ok"]}
    assert ok_tools == set(sandbox.get_tools()) - ({"write_spec"} if not spec_written else set())
    [evaluate_span] = fetch_spans(db_path, "sandbox.evaluate")
    assert evaluate_span["attributes"]["unit_test_pass_rate"] == 1.0
