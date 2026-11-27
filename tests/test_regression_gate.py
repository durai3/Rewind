"""Regression gate tests: thresholds, baseline comparison, Markdown report and CLI exit codes."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agent_bench.runner.benchmark import _SCHEMA
from agent_bench.runner.regression_gate import (
    GateThresholds,
    RegressionGate,
    load_groups,
    main,
)

ROOT = Path(__file__).resolve().parents[1]
GROUPS = [
    ("security", "star", "llm"),
    ("security", "star", "deterministic"),
    ("finance", "chain", "llm"),
]
GOOD = {"accuracy_score": 0.9, "total_tokens": 1000, "duration_ms": 100.0}


def _row(domain: str, topology: str, routing_mode: str, **overrides: Any) -> dict[str, Any]:
    return {
        "run_id": uuid.uuid4().hex,
        "timestamp_utc": "2026-11-25T00:00:00+00:00",
        "domain": domain,
        "topology": topology,
        "routing_mode": routing_mode,
        "adapter_type": "native",
        "iteration": 1,
        "duration_ms": GOOD["duration_ms"],
        "total_hops": 4,
        "total_prompt_tokens": 600,
        "total_completion_tokens": 400,
        "total_tokens": GOOD["total_tokens"],
        "accuracy_score": GOOD["accuracy_score"],
        "goal_achieved": 1,
        "converged": 1,
        "budget_exceeded": 0,
        "domain_metrics_json": "{}",
        "artifacts_json": "{}",
        "sweep_id": "sweep-a",
        "provider": "mock",
        "model": "mock-model",
        "status": "ok",
        "error": None,
    } | overrides


def _make_db(path: Path, rows: list[dict[str, Any]]) -> Path:
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(_SCHEMA)
        if rows:
            columns = list(rows[0])
            conn.executemany(
                f"INSERT INTO benchmark_runs ({', '.join(columns)}) "
                f"VALUES ({', '.join(':' + c for c in columns)})",
                rows,
            )
        conn.commit()
    return path


def _sweep(
    path: Path,
    overrides: dict[tuple[str, str, str], dict[str, Any]] | None = None,
    iterations: int = 2,
) -> Path:
    """Two healthy runs per group, with per-group column overrides."""
    overrides = overrides or {}
    rows = [
        _row(*group, iteration=i, **overrides.get(group, {}))
        for group in GROUPS
        for i in range(1, iterations + 1)
    ]
    return _make_db(path, rows)


@pytest.fixture
def baseline_db(tmp_path: Path) -> Path:
    return _sweep(tmp_path / "baseline.db")


# --------------------------------------------------------------------------- #
# Passing gate
# --------------------------------------------------------------------------- #


def test_identical_sweeps_pass(tmp_path: Path, baseline_db: Path) -> None:
    candidate = _sweep(tmp_path / "candidate.db")
    report = RegressionGate(candidate, baseline_db).evaluate()

    assert report.passed
    assert report.violations == []
    assert len(report.groups) == len(GROUPS)
    assert all(g.passed and g.token_change_pct == 0 for g in report.groups)
    assert report.candidate_runs == report.baseline_runs == 2 * len(GROUPS)


def test_changes_within_thresholds_pass(tmp_path: Path, baseline_db: Path) -> None:
    candidate = _sweep(
        tmp_path / "candidate.db",
        {GROUPS[0]: {"total_tokens": 1149, "duration_ms": 119.0, "accuracy_score": 0.75}},
    )
    report = RegressionGate(candidate, baseline_db).evaluate()

    assert report.passed, report.violations
    assert report.groups[-1].candidate.key == GROUPS[0]  # groups are sorted
    assert report.groups[-1].token_change_pct == pytest.approx(14.9)


def test_cli_pass_exits_zero_and_writes_reports(tmp_path: Path, baseline_db: Path) -> None:
    candidate = _sweep(tmp_path / "candidate.db")
    md, js = tmp_path / "out" / "gate.md", tmp_path / "out" / "gate.json"

    code = main(
        ["--db", str(candidate), "--baseline-db", str(baseline_db),
         "--markdown-out", str(md), "--json-out", str(js)]
    )

    assert code == 0
    text = md.read_text()
    assert "Benchmark regression gate: ✅ PASSED" in text
    assert "| ✅ | security | star | llm | 2/2 | 0.90 | 1,000 | +0.0% |" in text
    assert json.loads(js.read_text())["passed"] is True


def test_no_baseline_checks_absolute_thresholds_only(tmp_path: Path) -> None:
    candidate = _sweep(tmp_path / "candidate.db", {GROUPS[0]: {"total_tokens": 10**6}})
    report = RegressionGate(candidate).evaluate()

    assert report.passed
    assert report.baseline_db is None
    assert all(g.token_change_pct is None for g in report.groups)
    assert "No baseline given" in report.to_markdown()


def test_empty_baseline_is_reported_not_failed(tmp_path: Path) -> None:
    candidate = _sweep(tmp_path / "candidate.db")
    report = RegressionGate(candidate, tmp_path / "does_not_exist.db").evaluate()

    assert report.passed
    assert "token and latency checks were skipped" in report.to_markdown()


def test_new_and_missing_groups_are_not_compared(tmp_path: Path, baseline_db: Path) -> None:
    rows = [_row("software", "mesh", "llm", total_tokens=99_999)]
    rows += [_row(*group) for group in GROUPS[1:]]
    candidate = _make_db(tmp_path / "candidate.db", rows)
    report = RegressionGate(candidate, baseline_db).evaluate()

    assert report.passed
    assert report.missing_groups == ["security/star/llm"]
    markdown = report.to_markdown()
    assert "| software | mesh | llm | 1/1 | 0.90 | 99,999 | new |" in markdown
    assert "`security/star/llm`" in markdown


# --------------------------------------------------------------------------- #
# Failing gate
# --------------------------------------------------------------------------- #


def test_accuracy_drop_fails(tmp_path: Path, baseline_db: Path) -> None:
    candidate = _sweep(tmp_path / "candidate.db", {GROUPS[2]: {"accuracy_score": 0.5}})
    report = RegressionGate(candidate, baseline_db).evaluate()

    assert not report.passed
    [violation] = report.violations
    assert violation.rule == "min_accuracy"
    assert violation.group == "finance/chain/llm"
    assert violation.observed == 0.5 and violation.limit == 0.75
    assert main(["--db", str(candidate), "--baseline-db", str(baseline_db)]) == 1


def test_min_accuracy_is_configurable(tmp_path: Path) -> None:
    candidate = _sweep(tmp_path / "candidate.db", {GROUPS[2]: {"accuracy_score": 0.72}})

    assert main(["--db", str(candidate)]) == 1
    assert main(["--db", str(candidate), "--min-accuracy", "0.7"]) == 0


def test_token_increase_over_threshold_fails(
    tmp_path: Path, baseline_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    candidate = _sweep(tmp_path / "candidate.db", {GROUPS[1]: {"total_tokens": 1200}})

    code = main(["--db", str(candidate), "--baseline-db", str(baseline_db)])

    assert code == 1
    out = capsys.readouterr().out
    assert "Benchmark regression gate: ❌ FAILED" in out
    assert "| ❌ | security | star | deterministic | 2/2 | 0.90 | 1,200 | +20.0% |" in out
    assert "**security/star/deterministic**: tokens +20.0% vs baseline" in out
    assert main(
        ["--db", str(candidate), "--baseline-db", str(baseline_db),
         "--max-token-increase-pct", "25"]
    ) == 0


def test_latency_increase_over_threshold_fails(tmp_path: Path, baseline_db: Path) -> None:
    candidate = _sweep(tmp_path / "candidate.db", {GROUPS[0]: {"duration_ms": 150.0}})
    report = RegressionGate(candidate, baseline_db).evaluate()

    assert [v.rule for v in report.violations] == ["latency_increase"]
    assert report.violations[0].observed == pytest.approx(50.0)


def test_budget_exceeded_fails_unless_allowed(tmp_path: Path) -> None:
    rows = [_row(*GROUPS[0]), _row(*GROUPS[0], budget_exceeded=1)]
    candidate = _make_db(tmp_path / "candidate.db", rows)

    report = RegressionGate(candidate).evaluate()
    assert [v.rule for v in report.violations] == ["budget_exceeded"]
    assert "1 of 2 runs exceeded the token budget" in report.violations[0].message

    assert main(["--db", str(candidate)]) == 1
    assert main(["--db", str(candidate), "--allow-budget-exceeded"]) == 0


def test_group_with_only_failed_runs_fails(tmp_path: Path) -> None:
    rows = [
        _row(*GROUPS[0], status="error", error="boom", accuracy_score=None, total_tokens=None),
        _row(*GROUPS[1]),
    ]
    report = RegressionGate(_make_db(tmp_path / "candidate.db", rows)).evaluate()

    assert [(v.rule, v.group) for v in report.violations] == [
        ("no_successful_runs", "security/star/llm")
    ]


def test_failed_runs_are_excluded_from_means(tmp_path: Path) -> None:
    rows = [
        _row(*GROUPS[0]),
        _row(*GROUPS[0], status="error", accuracy_score=0.0, total_tokens=50_000),
    ]
    [group] = load_groups(_make_db(tmp_path / "candidate.db", rows))

    assert (group.runs, group.ok_runs) == (2, 1)
    assert group.avg_accuracy == 0.9 and group.avg_tokens == 1000


def test_missing_candidate_db_fails(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    report = RegressionGate(missing).evaluate()

    assert [v.rule for v in report.violations] == ["no_runs"]
    assert not missing.exists()  # opened read-only, never created
    assert main(["--db", str(missing)]) == 1


def test_sweep_id_filters_runs(tmp_path: Path) -> None:
    rows = [
        _row(*GROUPS[0], sweep_id="old", accuracy_score=0.1),
        _row(*GROUPS[0], sweep_id="new"),
    ]
    candidate = _make_db(tmp_path / "candidate.db", rows)

    assert main(["--db", str(candidate)]) == 1
    assert main(["--db", str(candidate), "--sweep-id", "new"]) == 0


def test_invalid_thresholds_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        GateThresholds(min_accuracy=1.5)
    with pytest.raises(ValidationError):
        GateThresholds(max_token_increase_pct=-1)
    with pytest.raises(SystemExit) as exc:
        main(["--db", str(tmp_path / "x.db"), "--min-accuracy", "2"])
    assert exc.value.code == 2


# --------------------------------------------------------------------------- #
# Module entrypoint (as invoked by .github/workflows/benchmark_gate.yml)
# --------------------------------------------------------------------------- #


def _gate(args: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"PYTHONPATH": str(ROOT / "src")}
    return subprocess.run(
        [sys.executable, "-m", "agent_bench.runner.regression_gate", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_module_entrypoint_exit_codes(tmp_path: Path, baseline_db: Path) -> None:
    good = _sweep(tmp_path / "good.db")
    worse = _sweep(
        tmp_path / "worse.db",
        {GROUPS[0]: {"accuracy_score": 0.4}, GROUPS[1]: {"total_tokens": 5000}},
    )

    passed = _gate(["--db", str(good), "--baseline-db", str(baseline_db)])
    assert passed.returncode == 0, passed.stderr
    assert "✅ PASSED" in passed.stdout

    failed = _gate(["--db", str(worse), "--baseline-db", str(baseline_db)])
    assert failed.returncode == 1, failed.stderr
    assert "### Violations (2)" in failed.stdout
