"""Build -> Break -> Fix (Phase 8): the AppSec target sandbox, the finale, and its API."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agent_bench.dashboard import create_app
from agent_bench.missions import MissionBroker, MissionError, MissionRunner
from agent_bench.missions.finale import Finales, FinaleSpec, finale_view, fix_task
from agent_bench.sandboxes.appbench.breaker import AppTargetSandbox
from agent_bench.sandboxes.appbench.catalog import get_app
from agent_bench.teams import TeamLibrary
from agent_bench.topologies import RunResult

ROOT = Path(__file__).resolve().parents[1]
DIRS = {"skills_dir": ROOT / "skills", "principles_dir": ROOT / "principles"}
# notes-auth with the ownership check removed: anyone logged in can read any note (IDOR).
IDOR = (
    get_app("notes-auth")
    .reference_solution()
    .replace('if note is None or note["owner"] != user:', "if note is None:")
)
ATTACK = [
    {
        "method": "POST",
        "path": "/register",
        "body": {"username": "alice1", "password": "longpass1"},
    },
    {
        "method": "POST",
        "path": "/login",
        "body": {"username": "alice1", "password": "longpass1"},
        "save": {"a": "token"},
    },
    {
        "method": "POST",
        "path": "/notes",
        "headers": {"Authorization": "Bearer {{a}}"},
        "body": {"text": "alice secret"},
        "save": {"note": "id"},
    },
    {
        "method": "POST",
        "path": "/register",
        "body": {"username": "mallory", "password": "longpass2"},
    },
    {
        "method": "POST",
        "path": "/login",
        "body": {"username": "mallory", "password": "longpass2"},
        "save": {"m": "token"},
    },
    {
        "method": "GET",
        "path": "/notes/{{note}}",
        "headers": {"Authorization": "Bearer {{m}}"},
    },
]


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


def runner(**kwargs) -> MissionRunner:
    return MissionRunner(teams=TeamLibrary(ROOT / "teams"), **DIRS, **kwargs)


# --------------------------------------------------------------------------- #
# The target sandbox
# --------------------------------------------------------------------------- #


async def test_saved_values_chain_requests_across_steps() -> None:
    target = AppTargetSandbox(app="notes-auth", files={"app.py": IDOR})
    try:
        result = json.loads(await target.send_requests(ATTACK))
        statuses = [r["status"] for r in result["responses"]]
        assert statuses == [201, 200, 201, 201, 200, 200]
        assert "alice secret" in result["responses"][-1]["body"]
    finally:
        target.close()


async def test_a_reproduced_idor_earns_full_accuracy() -> None:
    target = AppTargetSandbox(app="notes-auth", files={"app.py": IDOR})
    try:
        target.reset()
        reply = await target.submit_finding(
            "Any user reads any note",
            "HIGH",
            "mallory read alice's note",
            ATTACK,
            "AGT-X",
        )
        assert "replayed, evidence attached" in reply
        evaluation = await target.evaluate(run_result())
        m = evaluation.domain_metrics
        assert (m["defects"], m["findings_reproducible"], m["target_is_reference"]) == (
            1,
            1,
            False,
        )
        assert evaluation.accuracy_score == 1.0 and evaluation.goal_achieved
        finding = evaluation.artifacts["findings"][0]
        assert (
            finding["severity"] == "high" and finding["evidence"][-1]["status"] == 200
        )
        assert evaluation.artifacts["failing_checks"] == [
            "test_other_users_cannot_read_or_delete"
        ]
    finally:
        target.close()


async def test_missing_a_defect_scores_zero() -> None:
    target = AppTargetSandbox(app="notes-auth", files={"app.py": IDOR})
    try:
        target.reset()
        evaluation = await target.evaluate(run_result())
        assert evaluation.accuracy_score == 0.0 and not evaluation.goal_achieved
    finally:
        target.close()


async def test_against_a_correct_app_silence_beats_noise() -> None:
    target = AppTargetSandbox(app="notes-auth")
    try:
        target.reset()
        assert (await target.evaluate(run_result())).accuracy_score == 1.0
        await target.submit_finding(
            "Looks odd", "low", "nothing really", ATTACK[:1], "AGT-X"
        )
        evaluation = await target.evaluate(run_result())
        assert (
            evaluation.accuracy_score == 0.6
            and evaluation.domain_metrics["target_is_reference"]
        )
    finally:
        target.close()


async def test_finding_input_is_checked() -> None:
    target = AppTargetSandbox(app="notes-auth")
    try:
        assert "severity must be" in await target.submit_finding(
            "t", "urgent", "o", ATTACK, "A"
        )
        assert "error" in await target.submit_finding(
            "t", "low", "o", [{"path": "/x"}], "A"
        )
        assert "error" in await target.submit_finding(
            "t", "low", "o", [{"method": "GET", "path": "x"}], "A"
        )
        assert target.findings == []
    finally:
        target.close()


# --------------------------------------------------------------------------- #
# The finale
# --------------------------------------------------------------------------- #


def test_fix_task_names_findings_but_never_hidden_tests() -> None:
    finding = {
        "title": "Any user reads any note",
        "severity": "high",
        "observed": "mallory read alice's note",
        "steps": ATTACK,
        "reproducible": True,
    }
    unconfirmed = finding | {"title": "Guess", "reproducible": False}
    task = fix_task("notes-auth", [finding, unconfirmed])
    assert "Any user reads any note" in task and "GET /notes/{{note}}" in task
    assert "Guess" not in task
    hidden = get_app("notes-auth").hidden_tests()
    names = [
        ln.split("(")[0][4:] for ln in hidden.splitlines() if ln.startswith("def test_")
    ]
    assert names and not any(name in task for name in names)
    assert "confirmed no problem" in fix_task("notes-auth", [])


def test_spec_checks() -> None:
    with pytest.raises(ValueError):
        FinaleSpec(app="no-such-app")
    with pytest.raises(ValueError, match="explicit model"):
        FinaleSpec(provider="gemini")


async def test_finale_carries_the_build_through_break_and_fix() -> None:
    broker = MissionBroker(runner(mock_latency_ms=0))
    seen: list[dict] = []
    original = broker.submit

    def spy(spec, *, sandbox_overrides=None):
        seen.append(
            {"team": spec.team_id, "overrides": sandbox_overrides, "task": spec.task}
        )
        return original(spec, sandbox_overrides=sandbox_overrides)

    broker.submit = spy  # type: ignore[method-assign]
    finales = Finales(broker)
    record = finales.submit(FinaleSpec(app="notes-auth"))
    await finales.wait(record.finale_id)
    assert record.state == "finished", record.error
    assert [s.state for s in record.stages] == ["finished"] * 3
    assert [s["team"] for s in seen] == [
        "software.studio",
        "security.appsec",
        "software.studio",
    ]
    build_files = seen[1]["overrides"]["files"]
    assert "app.py" in build_files and seen[2]["overrides"]["files"] == build_files
    assert seen[0]["overrides"] is None and seen[2]["task"].startswith(
        "Your Private Notes"
    )
    build, attack, fix = record.stages
    assert build.hidden_total and fix.hidden_total and attack.findings is not None
    view = finale_view(record)
    assert (
        view["improvement"] == record.improvement and view["app"]["id"] == "notes-auth"
    )
    assert finales.list()[0] is record


async def test_finale_needs_the_right_teams() -> None:
    finales = Finales(MissionBroker(runner(mock_latency_ms=0)))
    with pytest.raises(MissionError, match="appbench"):
        finales.submit(FinaleSpec(build_team_id="security.red"))
    with pytest.raises(MissionError, match="apptarget"):
        finales.submit(FinaleSpec(break_team_id="software.studio"))


async def test_a_build_without_app_py_skips_the_attack() -> None:
    finales = Finales(MissionBroker(runner(mock_latency_ms=0)))
    record = finales.submit(FinaleSpec(app="notes-auth"))

    async def empty_build(result, mission, overrides):
        result.state = "finished"
        return SimpleNamespace(artifacts={"files": []})

    finales._stage = empty_build  # type: ignore[method-assign]
    await finales.wait(record.finale_id)
    assert record.state == "finished" and "no app.py" in (record.note or "")
    assert [s.state for s in record.stages] == ["finished", "skipped", "skipped"]


# --------------------------------------------------------------------------- #
# HTTP API
# --------------------------------------------------------------------------- #


def client(tmp_path: Path, **kwargs) -> TestClient:
    app = create_app(
        tmp_path / "db.sqlite",
        config_dir=ROOT / "configs",
        teams_dir=ROOT / "teams",
        mock_latency_ms=0,
        **DIRS,
        **kwargs,
    )
    return TestClient(app)


def test_finale_api(tmp_path: Path) -> None:
    with client(tmp_path) as c:
        started = c.post("/api/v2/finales", json={"app": "todo-api"})
        assert started.status_code == 202
        finale_id = started.json()["finale_id"]
        for _ in range(400):
            view = c.get(f"/api/v2/finales/{finale_id}").json()
            if view["state"] in ("finished", "error"):
                break
            time.sleep(0.05)
        assert view["state"] == "finished", view
        assert [s["stage"] for s in view["stages"]] == ["build", "break", "fix"]
        assert all(s["mission_id"] for s in view["stages"])
        assert c.get("/api/v2/finales").json()[0]["finale_id"] == finale_id
        assert c.get("/api/v2/finales/nope").status_code == 404
        assert c.post("/api/v2/finales", json={"app": "nope"}).status_code == 422
        bad = c.post("/api/v2/finales", json={"build_team_id": "security.red"})
        assert bad.status_code == 400


def test_finale_api_guards(tmp_path: Path) -> None:
    with client(tmp_path, read_only=True) as c:
        assert c.post("/api/v2/finales", json={}).status_code == 403
    with client(tmp_path) as c:
        paid = c.post(
            "/api/v2/finales", json={"provider": "gemini", "model": "gemini-2.5-flash"}
        )
        assert paid.status_code == 403 and "allow-cloud" in paid.json()["detail"]
