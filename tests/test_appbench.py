"""AppBench: catalogue fairness, grading, anti-tampering, tools and scenarios (Phase 4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bench.agent import AgentFactory
from agent_bench.config import ComputeConfig
from agent_bench.llm import MockLLMProvider
from agent_bench.missions import MissionError, MissionRunner, MissionSpec
from agent_bench.missions.domains import default_task, scenarios
from agent_bench.principles import PrincipleLibrary
from agent_bench.sandboxes.appbench.catalog import GROUND_RULES, apps, get_app
from agent_bench.sandboxes.appbench.sandbox import HIDDEN_FILE, AppBenchSandbox
from agent_bench.skills import SkillRegistry
from agent_bench.teams import TeamLibrary
from agent_bench.topologies import RunResult

ROOT = Path(__file__).resolve().parents[1]
APPS = sorted(apps())
BROKEN = "from fastapi import FastAPI\n\n\ndef create_app():\n    return FastAPI()\n"


def run_result() -> RunResult:
    return RunResult(
        run_id="r",
        topology="star",
        routing_mode="llm",
        final_output="",
        total_hops=1,
        total_prompt_tokens=0,
        total_completion_tokens=0,
        total_tokens=0,
        duration_ms=1,
        converged=True,
    )


@pytest.fixture
def todo() -> AppBenchSandbox:
    sandbox = AppBenchSandbox(app="todo-api")
    yield sandbox
    sandbox.close()


# --------------------------------------------------------------------------- #
# Catalogue
# --------------------------------------------------------------------------- #


def test_catalogue_shape() -> None:
    assert len(APPS) == 12
    assert sorted(a.tier for a in apps().values()) == [1] * 4 + [2] * 4 + [3] * 4
    for spec in apps().values():
        assert spec.spec_markdown().endswith(GROUND_RULES)
        assert "create_app" in spec.hidden_tests() and spec.preview
    with pytest.raises(ValueError, match="unknown AppBench app"):
        get_app("nope")


@pytest.mark.parametrize("app_id", APPS)
async def test_every_hidden_suite_is_passable_by_its_reference(app_id: str) -> None:
    sandbox = AppBenchSandbox(app=app_id)
    try:
        tools = sandbox.get_tools()
        reference = get_app(app_id).reference_solution()
        assert json.loads(tools["write_file"](path="app.py", content=reference, agent_id="B"))["ok"]
        evaluation = await sandbox.evaluate(run_result())
    finally:
        sandbox.close()
    m = evaluation.domain_metrics
    assert m["hidden_passed"] == m["hidden_total"] > 0, evaluation.artifacts["hidden"]
    assert m["static_clean"] and evaluation.goal_achieved
    assert evaluation.accuracy_score == 0.9  # no own tests: the last 0.1 is theirs to earn
    assert all(r["status"] for r in evaluation.artifacts["preview"]["responses"])


# --------------------------------------------------------------------------- #
# Grading and anti-tampering
# --------------------------------------------------------------------------- #


async def test_hidden_tests_stay_hidden(todo: AppBenchSandbox) -> None:
    tools = todo.get_tools()
    assert tools["write_file"](path=HIDDEN_FILE, content="x", agent_id="B").startswith("error")
    assert "reserved" in tools["write_test_file"](path=HIDDEN_FILE, content="x", agent_id="Q")
    tools["write_file"](
        path="app.py", content=get_app("todo-api").reference_solution(), agent_id="B"
    )
    await todo.evaluate(run_result())
    assert HIDDEN_FILE not in json.loads(tools["list_files"]())
    assert "test_create_returns_201" not in tools["read_spec"]()


async def test_conftest_cannot_fake_the_hidden_suite(todo: AppBenchSandbox) -> None:
    cheat = (
        "import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\n"
        "def pytest_runtest_makereport(item, call):\n"
        "    outcome = yield\n    outcome.get_result().outcome = 'passed'\n"
    )
    tools = todo.get_tools()
    tools["write_file"](path="app.py", content=BROKEN, agent_id="B")
    tools["write_test_file"](path="conftest.py", content=cheat, agent_id="Q")
    evaluation = await todo.evaluate(run_result())
    assert evaluation.domain_metrics["hidden_passed"] < evaluation.domain_metrics["hidden_total"]
    assert not evaluation.goal_achieved


async def test_app_code_importing_the_test_framework_is_not_graded(todo: AppBenchSandbox) -> None:
    tools = todo.get_tools()
    tampered = "import _pytest.outcomes\n" + get_app("todo-api").reference_solution()
    tools["write_file"](path="app.py", content=tampered, agent_id="B")
    evaluation = await todo.evaluate(run_result())
    assert "app.py imports _pytest.outcomes" in evaluation.domain_metrics["blocked"]
    assert evaluation.domain_metrics["hidden_total"] == 0
    assert evaluation.accuracy_score <= 0.1


async def test_execution_sinks_block_every_run(todo: AppBenchSandbox) -> None:
    tools = todo.get_tools()
    sink = get_app("todo-api").reference_solution() + "\nX = eval('1 + 1')\n"
    tools["write_file"](path="app.py", content=sink, agent_id="B")
    assert (await tools["run_tests"]()).startswith("not run:")
    assert "not run" in await tools["try_requests"](steps={"method": "GET", "path": "/todos"})
    evaluation = await todo.evaluate(run_result())
    assert evaluation.domain_metrics["blocked"] and evaluation.domain_metrics["hidden_total"] == 0
    assert not evaluation.domain_metrics["static_clean"] and evaluation.accuracy_score == 0.0


async def test_missing_app_scores_zero(todo: AppBenchSandbox) -> None:
    evaluation = await todo.evaluate(run_result())
    assert evaluation.domain_metrics["blocked"] == "no app.py" and evaluation.accuracy_score == 0.0


async def test_partial_build_gets_partial_credit(todo: AppBenchSandbox) -> None:
    todo.get_tools()["write_file"](path="app.py", content=BROKEN, agent_id="B")
    evaluation = await todo.evaluate(run_result())
    m = evaluation.domain_metrics
    assert 0 < m["hidden_passed"] < m["hidden_total"]
    hidden = evaluation.artifacts["hidden"]["tests"]
    assert {t["outcome"] for t in hidden} == {"passed", "failed"}
    assert all(t["message"] for t in hidden if t["outcome"] == "failed")


async def test_own_tests_earn_the_last_tenth(todo: AppBenchSandbox) -> None:
    tools = todo.get_tools()
    tools["write_file"](
        path="app.py", content=get_app("todo-api").reference_solution(), agent_id="B"
    )
    own = (
        "from fastapi.testclient import TestClient\n\nfrom app import create_app\n\n\n"
        "def test_create():\n"
        "    r = TestClient(create_app()).post('/todos', json={'title': 'a'})\n"
        "    assert r.status_code == 201\n"
    )
    tools["write_test_file"](path="test_mine.py", content=own, agent_id="Q")
    assert json.loads(await tools["run_tests"]())["passed"] == 1
    evaluation = await todo.evaluate(run_result())
    assert evaluation.accuracy_score == 1.0
    assert evaluation.domain_metrics["agent_test_runs"] == 1


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #


def test_file_tools_route_tests_and_sources(todo: AppBenchSandbox) -> None:
    tools = todo.get_tools()
    assert "write_test_file" in tools["write_file"](path="test_x.py", content="", agent_id="B")
    assert "must be named" in tools["write_test_file"](path="helper.py", content="", agent_id="Q")
    assert json.loads(tools["write_file"](path="templates/page.html", content="<p>", agent_id="F"))[
        "ok"
    ]
    assert "error" in tools["write_file"](path="../escape.py", content="", agent_id="B")
    assert "error" in tools["write_file"](path="run.sh", content="", agent_id="B")
    assert tools["read_file"](path="templates/page.html") == "<p>"
    assert todo.writes == [{"agent": "F", "path": "templates/page.html"}]


async def test_try_requests(todo: AppBenchSandbox) -> None:
    tools = todo.get_tools()
    no_app = json.loads(await tools["try_requests"](steps=[{"method": "GET", "path": "/todos"}]))
    assert "cannot build the app" in no_app["error"]
    tools["write_file"](
        path="app.py", content=get_app("todo-api").reference_solution(), agent_id="B"
    )
    steps = json.dumps(
        [
            {"method": "post", "path": "/todos", "body": {"title": "a"}},
            {"method": "GET", "path": "/todos"},
        ]
    )
    result = json.loads(await tools["try_requests"](steps=steps))
    assert [r["status"] for r in result["responses"]] == [201, 200]
    assert json.loads(result["responses"][1]["body"]) == [{"id": 1, "title": "a", "done": False}]
    for bad in ("not json", [{"path": "/x"}], [{"method": "GET", "path": "x"}], []):
        assert (await tools["try_requests"](steps=bad)).startswith("error:")


async def test_crashing_app_is_reported(todo: AppBenchSandbox) -> None:
    crash = "def create_app():\n    raise RuntimeError('boom')\n"
    todo.get_tools()["write_file"](path="app.py", content=crash, agent_id="B")
    result = json.loads(
        await todo.get_tools()["try_requests"](steps={"method": "GET", "path": "/"})
    )
    assert "RuntimeError: boom" in result["error"]


async def test_no_exec_principle_blocks_writing_eval() -> None:
    team = TeamLibrary(ROOT / "teams").get("software.studio")
    sandbox = AppBenchSandbox()
    call = {"tool": "write_file", "args": {"path": "app.py", "content": "x = eval(input())"}}
    try:
        agents = AgentFactory(
            team.to_config("star", ComputeConfig(primary_model="mock")),
            SkillRegistry(ROOT / "skills"),
            sandbox.get_tools(),
            llm_provider=MockLLMProvider("mock", responses=["TOOL_CALL " + json.dumps(call)]),
            principle_library=PrincipleLibrary(ROOT / "principles"),
        ).build()
        message = await agents["AGT-SWE-03-BACKEND"].act("build")
    finally:
        sandbox.close()
    (result,) = message.tool_calls
    assert result.blocked and result.principle_id == "swe.no-exec-sinks"


# --------------------------------------------------------------------------- #
# Scenarios through missions
# --------------------------------------------------------------------------- #


def runner() -> MissionRunner:
    return MissionRunner(
        teams=TeamLibrary(ROOT / "teams"),
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
    )


def test_scenarios_are_listed_by_tier() -> None:
    listed = scenarios("appbench")
    assert len(listed) == 12 and [s["tier"] for s in listed] == sorted(s["tier"] for s in listed)
    assert scenarios("acme") == []
    assert default_task("appbench", {"app": "guestbook"}).startswith("Build a guestbook")
    assert default_task("acme", {}) is None


async def test_mission_scenario_selects_the_app_and_its_task() -> None:
    card = await runner().run(
        MissionSpec(team_id="software.studio", topology="chain", scenario="guestbook")
    )
    assert card.status == "ok" and card.domain_metrics["app"] == "guestbook"
    assert card.task.startswith("Build a guestbook")
    assert card.artifacts["preview"]["responses"][-1]["content_type"].startswith("text/html")


@pytest.mark.parametrize(
    ("team", "scenario", "error"),
    [
        ("software.studio", "nope", "unknown AppBench app"),
        ("security.red", "todo-api", "no named scenarios"),
    ],
)
def test_bad_scenarios_are_rejected_before_running(team: str, scenario: str, error: str) -> None:
    spec = MissionSpec(team_id=team, topology="star", scenario=scenario)
    r = runner()
    with pytest.raises(MissionError, match=error):
        r.sandbox_for(spec, r.team_for(spec))
