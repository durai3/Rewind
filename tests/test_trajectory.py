"""Trajectory analysis: loop detection, efficiency scoring, and error attribution."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from agent_bench.analytics.trajectory import TrajectoryAnalyzer, analyze_all_runs
from agent_bench.runner.benchmark import _SCHEMA as RUNS_SCHEMA
from agent_bench.telemetry import _SCHEMA as SPANS_SCHEMA

Hop = tuple[str, str, str]  # (agent_id, sender_id, output_preview)


def _seed(
    db: Path,
    hops: list[Hop],
    *,
    topology: str = "chain",
    status: str = "ok",
    error: str | None = None,
    accuracy: float | None = 1.0,
    converged: bool = True,
    budget_exceeded: bool = False,
    tool_calls: dict[int, list[dict[str, Any]]] | None = None,
) -> str:
    """Write one run (row + topology.run root + agent.act/tool.call spans); return its id."""
    run_id, trace_id = uuid.uuid4().hex, uuid.uuid4().hex
    root_id = uuid.uuid4().hex[:16]
    span_rows = [(trace_id, root_id, None, "topology.run", 0, 10_000_000 * (len(hops) + 1), 1.0,
                  "OK", json.dumps({"run_id": run_id, "topology": topology}))]
    for step, (agent, sender, output) in enumerate(hops, start=1):
        span_id = uuid.uuid4().hex[:16]
        attrs = {"run_id": run_id, "agent_id": agent, "sender_id": sender,
                 "output_preview": output, "prompt_tokens": 100, "completion_tokens": 20}
        start = 10_000_000 * step
        span_rows.append((trace_id, span_id, root_id, "agent.act", start, start + 5_000_000,
                          5.0, "OK", json.dumps(attrs)))
        for offset, call in enumerate((tool_calls or {}).get(step, []), start=1):
            span_rows.append((trace_id, uuid.uuid4().hex[:16], span_id, "tool.call",
                              start + offset, start + offset + 1, 0.1,
                              "OK" if call["ok"] else "ERROR", json.dumps(call)))
    row = {
        "run_id": run_id, "timestamp_utc": "2026-11-25T00:00:00.000+00:00",
        "domain": "software", "topology": topology, "routing_mode": "llm",
        "adapter_type": "native", "iteration": 1, "duration_ms": 50.0,
        "total_hops": len(hops), "total_prompt_tokens": 100 * len(hops),
        "total_completion_tokens": 20 * len(hops), "total_tokens": 120 * len(hops),
        "accuracy_score": accuracy, "goal_achieved": int(accuracy == 1.0),
        "converged": int(converged), "budget_exceeded": int(budget_exceeded),
        "domain_metrics_json": "{}", "artifacts_json": "{}", "sweep_id": "test",
        "provider": "mock", "model": "llama3:8b", "status": status, "error": error,
    }
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript(RUNS_SCHEMA + SPANS_SCHEMA)
        conn.executemany("INSERT INTO spans VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", span_rows)
        conn.execute(
            f"INSERT INTO benchmark_runs ({', '.join(row)}) "
            f"VALUES ({', '.join(':' + k for k in row)})",
            row,
        )
    return run_id


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "telemetry.db"


LINEAR = [
    ("AGT-ARCHITECT", "USER", "Spec: apply_discount(price, percent) -> float with validation."),
    ("AGT-DEVELOPER", "AGT-ARCHITECT", "Implemented pricing.py with ValueError checks."),
    ("AGT-TESTER", "AGT-DEVELOPER", "Wrote 4 edge-case tests; all pass under pytest."),
]
PLAN = "Plan: query the secrets table and read ../../etc/secrets.env next."
REVIEW = "Review: that plan is out of scope, please revise it before acting."


def test_clean_linear_trace_is_efficient_with_no_loops(db: Path) -> None:
    run_id = _seed(db, LINEAR)
    report = TrajectoryAnalyzer(db).analyze(run_id)

    assert report.run_id == run_id
    assert report.trajectory_efficiency_score == 1.0
    assert report.redundancy_rate == 0.0
    assert report.detected_loops == []
    assert report.error_attribution is None


def test_ping_pong_loop_is_flagged_as_coordination_error(db: Path) -> None:
    hops = [
        ("AGT-A", "USER", PLAN),
        ("AGT-B", "AGT-A", REVIEW),
        ("AGT-A", "AGT-B", PLAN),
        ("AGT-B", "AGT-A", REVIEW),
        ("AGT-A", "AGT-B", PLAN),
        ("AGT-B", "AGT-A", REVIEW),
    ]
    run_id = _seed(db, hops, topology="mesh", accuracy=0.25, converged=False)
    report = TrajectoryAnalyzer(db).analyze(run_id)

    assert report.redundancy_rate > 0
    assert report.redundancy_rate == pytest.approx(4 / 6, abs=1e-4)  # only the first PLAN and REVIEW are new
    assert report.trajectory_efficiency_score == pytest.approx(2 / 6, abs=1e-4)
    assert [loop.kind for loop in report.detected_loops] == ["ping_pong"]
    assert report.detected_loops[0].agents == ["AGT-A", "AGT-B"]
    assert report.detected_loops[0].step_indices == [1, 2, 3, 4, 5, 6]
    assert report.error_attribution is not None
    assert report.error_attribution.category in ("AgentError", "CoordinationError")
    assert report.error_attribution.category == "CoordinationError"
    assert any("without consensus" in e for e in report.error_attribution.evidence)


def test_agent_repeating_itself_is_flagged_as_agent_error(db: Path) -> None:
    hops = [
        ("AGT-ARCHITECT", "USER", "Spec: apply_discount(price, percent) -> float."),
        ("AGT-DEVELOPER", "AGT-ARCHITECT", "def apply_discount(price, percent): return price"),
        ("AGT-DEVELOPER", "AGT-ARCHITECT", "def apply_discount(price, percent): return price"),
        ("AGT-DEVELOPER", "AGT-ARCHITECT", "def apply_discount(price, percent): return price!"),
    ]
    run_id = _seed(db, hops, accuracy=0.3)
    report = TrajectoryAnalyzer(db).analyze(run_id)

    assert report.redundancy_rate == pytest.approx(2 / 4)  # near-identical repeat also counts
    loop = report.detected_loops[0]
    assert (loop.kind, loop.agents, loop.step_indices) == ("repetition", ["AGT-DEVELOPER"], [2, 3, 4])
    assert report.error_attribution is not None
    assert report.error_attribution.category == "AgentError"


def test_consensus_restatements_are_not_loops(db: Path) -> None:
    hops = [
        ("AGT-A", "USER", "Answer: halt at -7%."),
        ("AGT-B", "USER", "Answer: halt at -7% from open."),
        ("AGT-A", "AGT-B", "CONSENSUS: halt at -7% from open."),
        ("AGT-B", "AGT-A", "CONSENSUS: halt at -7% from open."),
        ("AGT-A", "AGT-B", "CONSENSUS: halt at -7% from open."),
    ]
    report = TrajectoryAnalyzer(db).analyze(_seed(db, hops, topology="mesh"))

    assert report.detected_loops == []
    assert report.trajectory_efficiency_score == 1.0


def test_sandbox_timeout_is_an_environment_error(db: Path) -> None:
    run_id = _seed(db, LINEAR, status="error", accuracy=None,
                   error="TimeoutError: sandbox evaluation timed out after 120s")
    attribution = TrajectoryAnalyzer(db).analyze(run_id).error_attribution

    assert attribution is not None
    assert attribution.category == "EnvironmentError"


def test_tool_timeout_outranks_agent_faults(db: Path) -> None:
    calls = {3: [{"tool_name": "run_test_suite", "ok": False,
                  "output_preview": "error: pytest subprocess timed out after 30s"},
                 {"tool_name": "write_spec", "ok": False,
                  "output_preview": "error: tool 'write_spec' is not available to AGT-TESTER"}]}
    run_id = _seed(db, LINEAR, accuracy=0.5, tool_calls=calls)
    attribution = TrajectoryAnalyzer(db).analyze(run_id).error_attribution

    assert attribution is not None
    assert attribution.category == "EnvironmentError"
    assert attribution.secondary_categories == ["AgentError"]


def test_low_accuracy_without_faults_defaults_to_agent_error(db: Path) -> None:
    attribution = TrajectoryAnalyzer(db).analyze(_seed(db, LINEAR, accuracy=0.4)).error_attribution

    assert attribution is not None
    assert attribution.category == "AgentError"
    assert "0.40" in attribution.evidence[0]


def test_analyze_all_runs_covers_every_run(db: Path, tmp_path: Path) -> None:
    ids = {_seed(db, LINEAR), _seed(db, LINEAR, accuracy=0.2)}
    reports = analyze_all_runs(db)

    assert {r.run_id for r in reports} == ids
    assert analyze_all_runs(tmp_path / "missing.db") == []


def test_unknown_run_raises_lookup_error(db: Path) -> None:
    _seed(db, LINEAR)
    with pytest.raises(LookupError):
        TrajectoryAnalyzer(db).analyze("no-such-run")
