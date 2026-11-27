"""Sprint 7 tests: Flight Recorder dashboard API, query layer, CLI, and live server."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import sqlite3
import statistics
import subprocess
import sys
import time
import warnings
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from agent_bench import cli
from agent_bench.dashboard import STATIC_DIR, DashboardStore, create_app
from agent_bench.runner import BenchmarkRunner

with warnings.catch_warnings():
    # Starlette >= 1.0 prefers the optional `httpx2` backend for its TestClient
    # and warns when falling back to `httpx`. Only this import is affected.
    warnings.filterwarnings("ignore", message="Using `httpx` with `starlette.testclient`")
    from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "configs"
SKILLS_DIR = ROOT / "skills"
SEED_TOPOLOGIES = ["star", "tree", "mesh", "blackboard"]
SEED_RUNS = 3 * (len(SEED_TOPOLOGIES) + 2)  # 3 domains; deterministic only for star/tree


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db = tmp_path_factory.mktemp("dashboard") / "logs" / "telemetry_metrics.db"
    runner = BenchmarkRunner(
        ["security", "finance", "software"],
        SEED_TOPOLOGIES,  # type: ignore[arg-type]
        ["llm", "deterministic"],
        db_path=db,
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
    )
    records = asyncio.run(runner.run())
    assert len(records) == SEED_RUNS and all(r.status == "ok" for r in records)
    return db


def make_client(db: Path, **kwargs: Any) -> TestClient:
    return TestClient(create_app(db, config_dir=CONFIG_DIR, skills_dir=SKILLS_DIR, **kwargs))


@pytest.fixture(scope="module")
def client(seeded_db: Path) -> TestClient:
    return make_client(seeded_db)


def sql(db: Path, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(query, params)]


def find_run(client: TestClient, **filters: str) -> dict[str, Any]:
    [run] = client.get("/api/runs", params=filters).json()
    return run


# --------------------------------------------------------------------------- #
# 1. Static frontend
# --------------------------------------------------------------------------- #


def test_index_serves_the_dashboard_shell(client: TestClient) -> None:
    # The Flight Recorder moved to /recorder when the REWIND app took over "/".
    response = client.get("/recorder")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    assert "<title>agent_bench Flight Recorder</title>" in html
    assert "cytoscape/3.28.1/cytoscape.min.js" in html
    assert "chart.js@4.4.1/dist/chart.umd.min.js" in html
    assert "cdn.tailwindcss.com" in html and 'src="/static/app.js"' in html
    for element_id in (
        "sel-domain",
        "sel-topology",
        "sel-routing",
        "btn-trigger",
        "chart-accuracy",
        "chart-cost",
        "chart-hops",
        "cy",
        "btn-play",
        "btn-pause",
        "btn-back",
        "btn-forward",
        "scrubber",
        "artifacts-body",
    ):
        assert f'id="{element_id}"' in html, element_id


def test_app_js_is_served_and_never_uses_inner_html(client: TestClient) -> None:
    response = client.get("/static/app.js")
    assert response.status_code == 200
    script = response.text
    for function in ("renderCharts", "applyStep", "triggerRun", "renderSecurity", "renderFinance"):
        assert f"function {function}" in script
    # Span previews hold raw model output: rendering must stay text-only.
    for sink in (".innerHTML", ".outerHTML", "insertAdjacentHTML(", "document.write("):
        assert sink not in script, sink
    assert (STATIC_DIR / "app.js").read_text() == script


# --------------------------------------------------------------------------- #
# 2. GET /api/runs
# --------------------------------------------------------------------------- #


def test_runs_lists_seeded_runs_newest_first(client: TestClient, seeded_db: Path) -> None:
    runs = client.get("/api/runs").json()
    assert len(runs) == SEED_RUNS
    stamps = [r["timestamp_utc"] for r in runs]
    assert stamps == sorted(stamps, reverse=True)
    assert {r["run_id"] for r in runs} == {r["run_id"] for r in sql(seeded_db, "SELECT run_id FROM benchmark_runs")}
    run = runs[0]
    assert "artifacts" not in run and "artifacts_json" not in run
    assert isinstance(run["domain_metrics"], dict) and run["goal_achieved"] is True


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"domain": "security"}, 6),
        ({"topology": "star"}, 6),
        ({"routing_mode": "deterministic"}, 6),
        ({"domain": "finance", "topology": "tree", "routing_mode": "llm"}, 1),
        ({"topology": "chain"}, 0),
        ({"limit": "4"}, 4),
    ],
)
def test_runs_filters(client: TestClient, params: dict[str, str], expected: int) -> None:
    runs = client.get("/api/runs", params=params).json()
    assert len(runs) == expected
    for key in ("domain", "topology", "routing_mode"):
        if key in params:
            assert {r[key] for r in runs} <= {params[key]}


@pytest.mark.parametrize("params", [{"domain": "crypto"}, {"topology": "ring"}, {"limit": "0"}])
def test_runs_rejects_invalid_filters(client: TestClient, params: dict[str, str]) -> None:
    assert client.get("/api/runs", params=params).status_code == 422


# --------------------------------------------------------------------------- #
# 3. GET /api/summary
# --------------------------------------------------------------------------- #


def test_summary_groups_match_the_database(client: TestClient, seeded_db: Path) -> None:
    summary = client.get("/api/summary").json()
    assert (summary["total_runs"], summary["failed_runs"]) == (SEED_RUNS, 0)
    assert summary["overall_avg_accuracy"] == 1.0
    assert len(summary["groups"]) == SEED_RUNS and len(summary["by_topology"]) == 6

    rows = sql(seeded_db, "SELECT * FROM benchmark_runs")
    for group in summary["groups"]:
        members = [
            r for r in rows
            if (r["domain"], r["topology"], r["routing_mode"])
            == (group["domain"], group["topology"], group["routing_mode"])
        ]
        assert group["runs"] == len(members)
        assert group["avg_tokens"] == pytest.approx(statistics.fmean(m["total_tokens"] for m in members))
        assert group["avg_hops"] == pytest.approx(statistics.fmean(m["total_hops"] for m in members))
        assert group["avg_duration_ms"] == pytest.approx(
            statistics.fmean(m["duration_ms"] for m in members), abs=1e-3
        )
        assert group["avg_accuracy_score"] == 1.0

    cheapest = min(summary["by_topology"], key=lambda g: g["avg_tokens"])
    assert summary["cheapest_topology"]["topology"] == cheapest["topology"]
    assert summary["cheapest_topology"]["routing_mode"] == cheapest["routing_mode"] == "deterministic"
    # All accuracies tie at 1.0, so the cheaper combination wins the tie-break.
    assert summary["best_topology_by_accuracy"]["avg_tokens"] == cheapest["avg_tokens"]


def test_summary_hybrid_savings_is_computed_from_paired_domains(
    client: TestClient, seeded_db: Path
) -> None:
    savings = client.get("/api/summary").json()["hybrid_savings"]
    rows = sql(seeded_db, "SELECT domain, topology, routing_mode, total_tokens FROM benchmark_runs")

    def tokens(topology: str, mode: str) -> list[int]:
        return [r["total_tokens"] for r in sorted(rows, key=lambda r: r["domain"])
                if r["topology"] == topology and r["routing_mode"] == mode]

    pooled_llm, pooled_det = [], []
    for topology in ("star", "tree"):
        llm, det = tokens(topology, "llm"), tokens(topology, "deterministic")
        pooled_llm += llm
        pooled_det += det
        entry = savings["by_topology"][topology]
        expected = (statistics.fmean(llm) - statistics.fmean(det)) / statistics.fmean(llm) * 100
        assert entry["domains_compared"] == 3
        assert entry["savings_pct"] == pytest.approx(expected, abs=0.01)
        assert entry["llm_avg_tokens"] == pytest.approx(statistics.fmean(llm), abs=0.01)
        assert 0 < entry["savings_pct"] < 100
    overall = (statistics.fmean(pooled_llm) - statistics.fmean(pooled_det)) / statistics.fmean(pooled_llm)
    assert savings["overall_pct"] == pytest.approx(overall * 100, abs=0.01)


def test_hybrid_savings_only_compares_domains_with_both_modes() -> None:
    def row(domain: str, topology: str, mode: str, tokens: int) -> dict[str, Any]:
        return {"domain": domain, "topology": topology, "routing_mode": mode, "total_tokens": tokens}

    result = DashboardStore._hybrid_savings(
        [
            row("security", "star", "llm", 1000),
            row("security", "star", "deterministic", 300),
            row("finance", "star", "llm", 2000),
            row("finance", "star", "llm", 4000),  # two iterations average to 3000
            row("finance", "star", "deterministic", 1000),
            row("software", "star", "llm", 9999),  # no deterministic counterpart: ignored
            row("security", "tree", "llm", 500),
            row("security", "mesh", "llm", 100),
        ]
    )
    star = result["by_topology"]["star"]
    assert star["domains_compared"] == 2
    assert (star["llm_avg_tokens"], star["deterministic_avg_tokens"]) == (2000.0, 650.0)
    assert star["savings_pct"] == 67.5
    assert result["by_topology"]["tree"] is None
    assert result["overall_pct"] == 67.5


# --------------------------------------------------------------------------- #
# 4. GET /api/runs/{run_id}/replay
# --------------------------------------------------------------------------- #


def test_replay_timeline_matches_the_spans_table(client: TestClient, seeded_db: Path) -> None:
    run = find_run(client, domain="security", topology="star", routing_mode="llm")
    replay = client.get(f"/api/runs/{run['run_id']}/replay").json()

    node_ids = [n["id"] for n in replay["nodes"]]
    assert node_ids[0] == "SYSTEM" and replay["nodes"][0]["kind"] == "system"
    assert set(node_ids) == {"SYSTEM", "AGT-001-SCOUT", "AGT-002-MUTATOR", "AGT-003-BLENDER"}

    acts = sql(
        seeded_db,
        "SELECT * FROM spans WHERE name = 'agent.act' AND json_extract(attributes_json, '$.run_id') = ? "
        "ORDER BY start_time_ns",
        (run["run_id"],),
    )
    timeline = replay["timeline"]
    assert replay["total_hops"] == len(timeline) == len(acts) == run["total_hops"] > 0
    assert [h["span_id"] for h in timeline] == [a["span_id"] for a in acts]
    assert [h["step_index"] for h in timeline] == list(range(1, len(timeline) + 1))
    offsets = [h["timestamp_offset_ms"] for h in timeline]
    assert offsets == sorted(offsets) and offsets[0] >= 0
    required = {
        "step_index", "span_id", "sender_id", "receiver_id", "duration_ms", "prompt_tokens",
        "completion_tokens", "input_preview", "output_preview", "timestamp_offset_ms",
    }
    for hop, act in zip(timeline, acts):
        attrs = json.loads(act["attributes_json"])
        assert required <= set(hop)
        assert hop["receiver_id"] == attrs["agent_id"]
        assert (hop["prompt_tokens"], hop["completion_tokens"]) == (attrs["prompt_tokens"], attrs["completion_tokens"])
        assert hop["duration_ms"] == act["duration_ms"]
        assert hop["output_preview"] == attrs["output_preview"]
    assert timeline[0]["sender_id"] == "SYSTEM"  # USER pseudo-sender is shown as SYSTEM

    tool_parents = {
        r["parent_span_id"]
        for r in sql(seeded_db, "SELECT parent_span_id FROM spans WHERE name = 'tool.call' AND trace_id = ?",
                     (acts[0]["trace_id"],))
    }
    assert sum(len(h["tool_calls"]) for h in timeline) > 0
    assert {h["span_id"] for h in timeline if h["tool_calls"]} == tool_parents

    details = replay["run"]
    assert details["artifacts"]["remediation_policy"]["policy_id"].startswith("RP-")
    assert details["domain_metrics"]["vulnerability_yield"] == 1.0
    edge_pairs = {(e["source"], e["target"]) for e in replay["edges"]}
    assert all((s, h["receiver_id"]) in edge_pairs for h in timeline for s in h["senders"])


def test_replay_shows_shared_memory_and_multi_sender_edges(client: TestClient) -> None:
    board = client.get(f"/api/runs/{find_run(client, domain='finance', topology='blackboard')['run_id']}/replay").json()
    assert {"id": "blackboard", "kind": "shared_memory"} in board["nodes"]
    assert {h["sender_id"] for h in board["timeline"]} == {"blackboard"}

    mesh = client.get(f"/api/runs/{find_run(client, domain='software', topology='mesh')['run_id']}/replay").json()
    round_two = [h for h in mesh["timeline"] if len(h["senders"]) > 1]
    assert round_two and all(len(h["senders"]) == 2 for h in round_two)
    assert mesh["run"]["artifacts"]["code_audit_report"]["tests_passed"] == 4


def test_replay_of_unknown_run_is_404(client: TestClient) -> None:
    response = client.get("/api/runs/does-not-exist/replay")
    assert response.status_code == 404 and "not found" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# 5. POST /api/runs/trigger
# --------------------------------------------------------------------------- #


def test_trigger_runs_finance_mesh_and_is_immediately_replayable(
    seeded_db: Path, tmp_path: Path
) -> None:
    db = tmp_path / "telemetry_metrics.db"
    shutil.copy(seeded_db, db)
    live = make_client(db)

    response = live.post(
        "/api/runs/trigger",
        json={"domain": "finance", "topology": "mesh", "routing_mode": "llm", "provider": "mock"},
    )
    assert response.status_code == 200
    body = response.json()
    run_id = body["run_id"]
    assert body["status"] == "ok" and body["error"] is None
    assert body["summary"]["domain"] == "finance" and body["summary"]["topology"] == "mesh"
    assert body["summary"]["accuracy_score"] == 1.0 and "artifacts" not in body["summary"]

    runs = live.get("/api/runs").json()
    assert len(runs) == SEED_RUNS + 1 and runs[0]["run_id"] == run_id
    replay = live.get(f"/api/runs/{run_id}/replay").json()
    assert replay["total_hops"] == body["summary"]["total_hops"] > 0
    assert replay["run"]["artifacts"]["stress_test_report"]["circuit_breaker_accurate"] is True
    assert live.get("/api/summary").json()["total_runs"] == SEED_RUNS + 1


def test_trigger_defaults_and_creates_a_missing_database(tmp_path: Path) -> None:
    db = tmp_path / "fresh" / "telemetry_metrics.db"
    live = make_client(db)
    response = live.post("/api/runs/trigger", json={"domain": "security", "topology": "star"})
    assert response.status_code == 200
    summary = response.json()["summary"]
    assert (summary["routing_mode"], summary["provider"]) == ("llm", "mock")
    assert db.is_file() and len(live.get("/api/runs").json()) == 1


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"domain": "finance", "topology": "chain", "routing_mode": "deterministic"}, 400),
        ({"domain": "crypto", "topology": "star"}, 422),
        ({"domain": "finance", "topology": "ring"}, 422),
        ({"domain": "finance", "topology": "star", "provider": "openai"}, 422),
        ({"topology": "star"}, 422),
    ],
)
def test_trigger_validates_requests(tmp_path: Path, payload: dict[str, str], status: int) -> None:
    db = tmp_path / "t.db"
    assert make_client(db).post("/api/runs/trigger", json=payload).status_code == status
    assert not db.exists()


def test_read_only_dashboard_refuses_to_trigger(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    read_only = make_client(db, read_only=True)
    response = read_only.post("/api/runs/trigger", json={"domain": "finance", "topology": "star"})
    assert response.status_code == 403
    assert read_only.get("/api/health").json()["read_only"] is True
    assert not db.exists()


# --------------------------------------------------------------------------- #
# 6. Empty databases
# --------------------------------------------------------------------------- #


def test_missing_database_returns_empty_results_without_creating_it(tmp_path: Path) -> None:
    db = tmp_path / "missing.db"
    empty = make_client(db)
    assert empty.get("/api/runs").json() == []
    summary = empty.get("/api/summary").json()
    assert summary["total_runs"] == 0 and summary["groups"] == []
    assert summary["overall_avg_accuracy"] is None and summary["cheapest_topology"] is None
    assert summary["best_topology_by_accuracy"] is None
    assert summary["hybrid_savings"] == {"overall_pct": None, "by_topology": {"star": None, "tree": None}}
    assert empty.get("/api/runs/x/replay").status_code == 404
    assert empty.get("/api/health").json()["db_exists"] is False
    assert empty.get("/").status_code == 200
    assert not db.exists()


def test_database_with_spans_but_no_runs_table(tmp_path: Path) -> None:
    db = tmp_path / "spans_only.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE spans (name TEXT)")
    store = DashboardStore(db)
    assert store.list_runs() == [] and store.summary()["total_runs"] == 0
    assert store.replay("anything") is None


# --------------------------------------------------------------------------- #
# 7. CLI & live server
# --------------------------------------------------------------------------- #


def test_cli_dashboard_subcommand_starts_uvicorn(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_run(app: FastAPI, **kwargs: Any) -> None:
        calls.append({"app": app, **kwargs})

    monkeypatch.setattr("uvicorn.run", fake_run)
    db = tmp_path / "t.db"
    assert cli.main(["dashboard", "--host", "127.0.0.1", "--port", "8123", "--db", str(db)]) == 0
    [call] = calls
    assert isinstance(call["app"], FastAPI)
    assert (call["host"], call["port"]) == ("127.0.0.1", 8123)
    out = capsys.readouterr()
    assert "http://127.0.0.1:8123" in out.out and "warning" not in out.err

    cli.main(["dashboard", "--host", "0.0.0.0", "--db", str(db)])
    assert "warning: serving on 0.0.0.0" in capsys.readouterr().err
    cli.main(["dashboard", "--host", "0.0.0.0", "--db", str(db), "--read-only"])
    assert "warning" not in capsys.readouterr().err


def _free_port() -> int:
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_live_dashboard_server_smoke(seeded_db: Path) -> None:
    port = _free_port()
    env = os.environ | {"PYTHONPATH": str(ROOT / "src")}
    server = subprocess.Popen(
        [sys.executable, "-m", "agent_bench.cli", "dashboard", "--port", str(port),
         "--db", str(seeded_db), "--read-only"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 20
        while True:
            try:
                health = httpx.get(f"{base}/api/health", timeout=1.0)
                break
            except httpx.TransportError:
                if time.monotonic() > deadline or server.poll() is not None:
                    pytest.fail(f"dashboard did not start: {server.stdout.read() if server.stdout else ''}")
                time.sleep(0.2)
        assert health.json()["read_only"] is True
        assert httpx.get(base, timeout=5).status_code == 200
        assert len(httpx.get(f"{base}/api/runs", timeout=5).json()) == SEED_RUNS
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
        if server.stdout:
            server.stdout.close()
