"""Missions: runner, per-seat cost, broker, v2 API with SSE, and CLI (Phase 1.6)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent_bench.cli import main
from agent_bench.dashboard import create_app
from agent_bench.events import EventEmitter, RunEvent
from agent_bench.missions import (
    MissionBroker,
    MissionError,
    MissionRunner,
    MissionSpec,
    seat_costs,
)
from agent_bench.teams import TeamLibrary
from agent_bench.topologies import RunResult

ROOT = Path(__file__).resolve().parents[1]
DIRS = {
    "skills_dir": ROOT / "skills",
    "principles_dir": ROOT / "principles",
}
READY_TEAMS = ["security.red", "security.blue", "finance.desk", "software.studio"]


def preview_teams(tmp_path: Path) -> Path:
    """A teams directory whose security.blue is a preview, for the preview guards."""
    import shutil

    teams = tmp_path / "teams"
    shutil.copytree(ROOT / "teams", teams)
    blue = teams / "security" / "blue.yaml"
    blue.write_text(blue.read_text().replace("status: ready", "status: preview", 1))
    return teams


def runner(db_path: Path | None = None, **kwargs: Any) -> MissionRunner:
    return MissionRunner(teams=TeamLibrary(ROOT / "teams"), db_path=db_path, **DIRS, **kwargs)


def app_client(db_path: Path, **kwargs: Any) -> TestClient:
    app = create_app(
        db_path,
        config_dir=ROOT / "configs",
        teams_dir=ROOT / "teams",
        mock_latency_ms=0,
        **DIRS,
        **kwargs,
    )
    return TestClient(app)


# --------------------------------------------------------------------------- #
# Spec and runner
# --------------------------------------------------------------------------- #


def test_spec_validation() -> None:
    assert MissionSpec(team_id="t", topology="star").resolved_model == "mock"
    assert MissionSpec(team_id="t", topology="star", provider="ollama").resolved_model == (
        "qwen3:8b"
    )
    with pytest.raises(ValidationError, match="needs an explicit model"):
        MissionSpec(team_id="t", topology="star", provider="gemini")
    with pytest.raises(ValidationError):
        MissionSpec(team_id="t", topology="star", max_rounds=0)
    with pytest.raises(ValidationError):
        MissionSpec(team_id="t", topology="ring")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("spec", "error"),
    [
        (MissionSpec(team_id="nope", topology="star"), "Unknown team"),
        (MissionSpec(team_id="security.blue", topology="star"), "is a preview"),
        (
            MissionSpec(team_id="security.red", topology="mesh", routing_mode="deterministic"),
            "does not support",
        ),
    ],
)
def test_team_for_rejects_missions_that_cannot_start(
    tmp_path: Path, spec: MissionSpec, error: str
) -> None:
    previews = MissionRunner(teams=TeamLibrary(preview_teams(tmp_path)), **DIRS)
    with pytest.raises(MissionError, match=error):
        previews.team_for(spec)


@pytest.mark.parametrize("team_id", READY_TEAMS)
async def test_mission_runs_grades_costs_and_records(tmp_path: Path, team_id: str) -> None:
    db = tmp_path / "missions.db"
    events: list[RunEvent] = []
    card = await runner(db).run(
        MissionSpec(team_id=team_id, topology="tree"), emitter=EventEmitter(events.append)
    )

    assert card.status == "ok" and card.error is None
    assert card.accuracy_score is not None and 0 <= card.accuracy_score <= 1
    assert card.total_tokens == card.prompt_tokens + card.completion_tokens > 0
    assert card.total_tokens == sum(s.prompt_tokens + s.completion_tokens for s in card.seat_costs)
    assert len(card.seat_costs) == 6 and card.cost_usd == 0.0  # the mock is free
    assert card.total_hops == 11 and card.tool_calls > 0

    types = [e.type for e in events]
    assert types[0] == "MISSION_STARTED" and types[-1] == "MISSION_FINISHED"
    assert types.index("RUN_FINISHED") < types.index("EVALUATION") < len(types) - 1
    assert len(events[0].data["agents"]) == 6
    assert events[-1].data["scorecard"]["run_id"] == card.run_id

    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute(
            "SELECT sweep_id, domain, topology, status, accuracy_score, domain_metrics_json "
            "FROM benchmark_runs WHERE run_id = ?",
            (card.run_id,),
        ).fetchone()
        acts = conn.execute(
            "SELECT COUNT(*) FROM spans WHERE name = 'agent.act' "
            "AND json_extract(attributes_json, '$.run_id') = ?",
            (card.run_id,),
        ).fetchone()[0]
    assert row[0] == f"mission-{card.mission_id}" and row[2:4] == ("tree", "ok")
    assert row[4] == card.accuracy_score
    assert json.loads(row[5])["team_id"] == team_id
    assert acts == card.total_hops


async def test_mission_without_db_persists_nothing(tmp_path: Path) -> None:
    card = await runner(None).run(MissionSpec(team_id="security.red", topology="chain"))
    assert card.status == "ok" and card.total_hops == 6
    assert list(tmp_path.iterdir()) == []


async def test_run_failure_becomes_an_error_scorecard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def explode(self, *args: Any, **kwargs: Any) -> RunResult:
        raise RuntimeError("model server went away")

    monkeypatch.setattr("agent_bench.topologies.base.BaseTopology.run", explode)
    events: list[RunEvent] = []
    db = tmp_path / "m.db"
    card = await runner(db).run(
        MissionSpec(team_id="software.studio", topology="star"),
        emitter=EventEmitter(events.append),
    )
    assert card.status == "error" and card.error == "RuntimeError: model server went away"
    assert [e.type for e in events] == ["MISSION_STARTED", "MISSION_ERROR"]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT status, error FROM benchmark_runs").fetchone() == (
            "error",
            card.error,
        )


def test_seat_costs_price_each_model_and_flag_unknown_ones() -> None:
    def hop(sender: str, model: str, prompt: int, completion: int) -> dict[str, Any]:
        return {
            "sender_id": sender,
            "model": model,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
        }

    result = RunResult(
        run_id="r", topology="star", routing_mode="llm", final_output="", total_hops=3,
        total_prompt_tokens=0, total_completion_tokens=0, total_tokens=0, duration_ms=1,
        converged=True,
        transcript=[
            hop("LEAD", "gemini-2.5-flash", 1_000_000, 0),
            hop("LEAD", "gemini-2.5-flash", 0, 1_000_000),
            hop("W", "mock", 10, 10),
        ],
    )
    seats, total, unpriced = seat_costs(result)
    assert total == pytest.approx(0.30 + 2.50) and unpriced == []
    assert {s.agent_id: s.usd for s in seats}["W"] == 0.0

    result.transcript.append(hop("X", "mystery-cloud-model", 5, 5))
    _, total, unpriced = seat_costs(result)
    assert total is None and unpriced == ["mystery-cloud-model"]


# --------------------------------------------------------------------------- #
# Broker
# --------------------------------------------------------------------------- #


async def test_broker_runs_missions_and_replays_events_to_late_viewers() -> None:
    broker = MissionBroker(runner(None, mock_latency_ms=1), max_concurrent=1)
    first = broker.submit(MissionSpec(team_id="security.red", topology="chain"))
    second = broker.submit(MissionSpec(team_id="finance.desk", topology="chain"))
    assert second.state == "queued"

    live = [e async for e in broker.events(first.mission_id)]  # follows until done
    await broker.wait(second.mission_id)
    assert first.state == second.state == "finished"
    assert [e.seq for e in live] == list(range(1, len(live) + 1))
    assert live[-1].type == "MISSION_FINISHED"

    resumed = [e async for e in broker.events(first.mission_id, after=5)]
    assert [e.seq for e in resumed] == list(range(6, len(live) + 1))
    assert [r.mission_id for r in broker.list()] == [second.mission_id, first.mission_id]
    assert first.summary()["accuracy_score"] == first.scorecard.accuracy_score  # type: ignore[union-attr]


async def test_broker_heartbeat_and_validation() -> None:
    broker = MissionBroker(runner(None, mock_latency_ms=60))
    with pytest.raises(MissionError, match="Unknown team"):
        broker.submit(MissionSpec(team_id="security.purple", topology="star"))
    record = broker.submit(MissionSpec(team_id="security.red", topology="chain"))
    seen: list[RunEvent | None] = []
    async for event in broker.events(record.mission_id, heartbeat_s=0.01):
        seen.append(event)
    assert None in seen  # idle keep-alives while the slow mock thinks
    assert seen[-1] is not None and seen[-1].type == "MISSION_FINISHED"


async def test_broker_marks_cancelled_missions_and_evicts_old_ones() -> None:
    broker = MissionBroker(runner(None, mock_latency_ms=200), history=1)
    slow = broker.submit(MissionSpec(team_id="security.red", topology="mesh"))
    await asyncio.sleep(0.05)
    await broker.shutdown()
    assert slow.state == "error" and slow.error == "cancelled"
    fast = MissionBroker(runner(None), history=1)
    a = fast.submit(MissionSpec(team_id="security.red", topology="chain"))
    await fast.wait(a.mission_id)
    b = fast.submit(MissionSpec(team_id="security.red", topology="chain"))
    await fast.wait(b.mission_id)
    assert [r.mission_id for r in fast.list()] == [b.mission_id]
    with pytest.raises(KeyError, match="not found"):
        fast.get(a.mission_id)


# --------------------------------------------------------------------------- #
# HTTP API
# --------------------------------------------------------------------------- #


def test_catalogue_endpoints(tmp_path: Path) -> None:
    client = app_client(tmp_path / "db.sqlite")
    domains = client.get("/api/v2/domains").json()
    assert [d["key"] for d in domains] == ["security", "finance", "software"]
    security = domains[0]
    assert {t["team_id"]: t["status"] for t in security["teams"]} == {
        "security.appsec": "ready",
        "security.blue": "ready",
        "security.red": "ready",
    }

    topologies = client.get("/api/v2/topologies").json()
    assert [t["key"] for t in topologies] == [
        "star", "tree", "mesh", "chain", "blackboard", "debate",
    ]
    assert {t["key"] for t in topologies if t["supports_deterministic"]} == {"star", "tree"}

    team = client.get("/api/v2/teams/security.red").json()
    assert team["lead"] == "COMMAND" and len(team["agents"]) == 6
    blender = next(a for a in team["agents"] if a["codename"] == "BLENDER")
    assert blender["skills"][0]["name"] == "agentic-app-attacks"
    assert blender["principal"]["scope"] == ["*.rewind.internal"]
    enforced = {p["id"] for p in team["principles"] if p["enforcement"] == "hard"}
    assert {"sec.rules-of-engagement", "global.no-real-credentials"} <= enforced
    assert set(team["seats"]) == {"star", "tree", "mesh", "chain", "blackboard", "debate"}
    assert client.get("/api/v2/teams/nope").status_code == 404


def test_mission_lifecycle_over_http_with_sse(tmp_path: Path) -> None:
    with app_client(tmp_path / "db.sqlite") as client:
        started = client.post(
            "/api/v2/missions", json={"team_id": "security.red", "topology": "star"}
        )
        assert started.status_code == 202
        mission_id = started.json()["mission_id"]

        with client.stream("GET", started.json()["events_url"]) as stream:
            assert stream.headers["content-type"].startswith("text/event-stream")
            body = "".join(stream.iter_text())
        frames = [f for f in body.split("\n\n") if f.strip()]
        types = [line.split(": ", 1)[1] for f in frames for line in f.splitlines()
                 if line.startswith("event: ")]
        assert types[0] == "MISSION_STARTED" and types[-2:] == ["MISSION_FINISHED", "END"]
        assert json.loads(frames[-1].split("data: ", 1)[1]) == {"state": "finished", "error": None}

        detail = client.get(f"/api/v2/missions/{mission_id}").json()
        assert detail["state"] == "finished" and detail["scorecard"]["total_hops"] == 11
        assert client.get("/api/v2/missions").json()[0]["mission_id"] == mission_id

        # Resume after event 3, as EventSource does with Last-Event-ID.
        with client.stream(
            "GET", f"/api/v2/missions/{mission_id}/events", headers={"Last-Event-ID": "3"}
        ) as stream:
            resumed = "".join(stream.iter_text())
        assert resumed.split("\n", 1)[0] == "id: 4"

        # The mission is a run like any other: listed and replayable.
        run_id = detail["scorecard"]["run_id"]
        assert run_id in {r["run_id"] for r in client.get("/api/runs").json()}
        assert client.get(f"/api/runs/{run_id}/replay").status_code == 200


def test_mission_start_guards(tmp_path: Path) -> None:
    client = app_client(tmp_path / "db.sqlite")
    post = lambda body: client.post("/api/v2/missions", json=body)  # noqa: E731
    gemini = {"team_id": "security.red", "topology": "star", "provider": "gemini", "model": "g"}
    assert post(gemini).status_code == 403
    assert post({"team_id": "security.nobody", "topology": "star"}).status_code == 400
    assert post({"team_id": "security.red", "topology": "ring"}).status_code == 422
    assert post({"team_id": "security.red", "topology": "star", "rogue": 1}).status_code == 422
    assert client.get("/api/v2/missions/nope").status_code == 404
    assert client.get("/api/v2/missions/nope/events").status_code == 404

    read_only = app_client(tmp_path / "db.sqlite", read_only=True)
    assert read_only.post(
        "/api/v2/missions", json={"team_id": "security.red", "topology": "star"}
    ).status_code == 403


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cli(*args: str) -> list[str]:
    return [*args, "--teams-dir", str(ROOT / "teams")]


def test_cli_teams(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(_cli("teams")) == 0
    out = capsys.readouterr().out
    assert "security.red" in out and "preview" in out and "COMMAND" in out


def test_cli_mission(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_json = tmp_path / "card.json"
    code = main(
        _cli(
            "mission", "--team", "finance.desk", "--topology", "tree",
            "--skills-dir", str(ROOT / "skills"), "--principles-dir", str(ROOT / "principles"),
            "--db-path", str(tmp_path / "m.db"), "--json-out", str(out_json),
        )
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "tree topology, 6 agents, 5 links" in out and "Scorecard  finance.desk" in out
    assert "blocked by principal.max_tool_calls" in out
    assert json.loads(out_json.read_text())["status"] == "ok"


def test_cli_mission_rejects_bad_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    previews = str(preview_teams(tmp_path))
    args = ["mission", "--team", "security.blue", "--topology", "star", "--teams-dir", previews]
    assert main(args) == 2
    assert "is a preview" in capsys.readouterr().err
    assert main(_cli("mission", "--team", "security.red", "--topology", "star",
                     "--provider", "gemini")) == 2
    assert "needs an explicit model" in capsys.readouterr().err
