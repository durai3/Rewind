"""Sprint 8 tests: statistics, figures, LaTeX tables, report, resilient batch runner, CLI."""

from __future__ import annotations

import asyncio
import math
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import matplotlib.image as mpimg
import pandas as pd
import pytest
from opentelemetry.sdk.trace import TracerProvider

from agent_bench import cli
from agent_bench.agent import Participant
from agent_bench.analytics import (
    FIGURES,
    NoDataError,
    analyze,
    analyze_db,
    confidence_interval,
    export_tables,
    generate_figures,
    group_stats,
    holm_adjust,
    hybrid_savings,
    kruskal_by_domain,
    load_runs,
    mannwhitney_routing,
    pareto_front,
    run_analysis,
)
from agent_bench.analytics.latex_export import escape
from agent_bench.analytics.stats import cheapest_topology, domain_balanced
from agent_bench.config import FrameworkConfig
from agent_bench.llm import BaseLLMProvider
from agent_bench.runner import BenchmarkRunner, native_agents
from agent_bench.runner.resilient_batch import (
    OllamaUnavailableError,
    ResilientBatchRunner,
    check_ollama,
)
from agent_bench.sandboxes import BaseSandbox

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "configs"
SKILLS_DIR = ROOT / "skills"
DOMAINS = ["security", "finance", "software"]
TOPOLOGIES = ["star", "mesh", "tree", "chain", "blackboard", "debate"]
ITERATIONS = 3
SEED_RUNS = 3 * (6 + 2) * ITERATIONS  # 72


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db = tmp_path_factory.mktemp("analytics") / "logs" / "telemetry_metrics.db"
    runner = BenchmarkRunner(
        DOMAINS,  # type: ignore[arg-type]
        TOPOLOGIES,  # type: ignore[arg-type]
        ["llm", "deterministic"],
        iterations=ITERATIONS,
        db_path=db,
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
    )
    records = asyncio.run(runner.run())
    assert len(records) == SEED_RUNS and all(r.status == "ok" for r in records)
    return db


@pytest.fixture(scope="module")
def runs(seeded_db: Path) -> pd.DataFrame:
    return load_runs(seeded_db)


@pytest.fixture(scope="module")
def artifacts_dir(seeded_db: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("reports")
    run_analysis(seeded_db, out)
    return out


def synthetic(rows: list[tuple[str, str, str, float, float]]) -> pd.DataFrame:
    """Runs from (domain, topology, routing_mode, total_tokens, duration_ms)."""
    return pd.DataFrame(
        [
            {
                "domain": d, "topology": t, "routing_mode": m, "total_tokens": tok,
                "duration_ms": ms, "accuracy_score": 1.0, "total_hops": 2.0,
                "provider": "mock", "model": "m",
            }
            for d, t, m, tok, ms in rows
        ]
    )


def batch(db: Path, **kwargs: Any) -> ResilientBatchRunner:
    params: dict[str, Any] = {
        "domains": ["finance"],
        "topologies": ["star", "chain"],
        "routing_modes": ["llm", "deterministic"],
        "iterations": 2,
        "provider": "mock",
        "db_path": db,
        "config_dir": CONFIG_DIR,
        "skills_dir": SKILLS_DIR,
    } | kwargs
    return ResilientBatchRunner(**params)


def row_count(db: Path, where: str = "1") -> int:
    with closing(sqlite3.connect(db)) as conn:
        return int(conn.execute(f"SELECT COUNT(*) FROM benchmark_runs WHERE {where}").fetchone()[0])


# --------------------------------------------------------------------------- #
# 1. Statistics
# --------------------------------------------------------------------------- #


def test_load_runs_reads_the_seeded_database(runs: pd.DataFrame) -> None:
    assert len(runs) == SEED_RUNS
    assert set(runs["domain"]) == set(DOMAINS) and set(runs["topology"]) == set(TOPOLOGIES)
    assert (runs["status"] == "ok").all()
    assert str(runs["goal_achieved"].dtype) == "boolean"


def test_load_runs_handles_missing_or_empty_databases(tmp_path: Path) -> None:
    assert load_runs(tmp_path / "missing.db").empty
    db = tmp_path / "other.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE spans (name TEXT)")
    frame = load_runs(db)
    assert frame.empty and "accuracy_score" in frame.columns
    assert group_stats(frame).empty


def test_group_stats_report_mean_std_median_and_ci(runs: pd.DataFrame) -> None:
    groups = group_stats(runs)
    assert len(groups) == 24 and (groups["n"] == ITERATIONS).all()
    assert (groups["note"] == "").all()
    for row in groups.itertuples():
        members = runs[
            (runs["domain"] == row.domain)
            & (runs["topology"] == row.topology)
            & (runs["routing_mode"] == row.routing_mode)
        ]
        assert row.total_tokens_mean == pytest.approx(members["total_tokens"].mean())
        assert row.duration_ms_median == pytest.approx(members["duration_ms"].median())
        assert row.duration_ms_std == pytest.approx(members["duration_ms"].std(ddof=1))
        assert row.duration_ms_ci95_low <= row.duration_ms_mean <= row.duration_ms_ci95_high
        assert row.accuracy_score_mean == 1.0 and row.accuracy_score_std == 0.0


def test_confidence_interval_uses_student_t() -> None:
    low, high = confidence_interval([1.0, 2.0, 3.0])
    margin = 4.302652729749464 / math.sqrt(3)  # t(0.975, 2) * SD(=1) / sqrt(3)
    assert (low, high) == (pytest.approx(2 - margin), pytest.approx(2 + margin))
    assert confidence_interval([5.0, 5.0]) == (5.0, 5.0)
    assert confidence_interval([7.0]) == (None, None)


def test_small_groups_are_flagged_not_crashed() -> None:
    frame = synthetic(
        [
            ("security", "star", "llm", 100, 1.0),
            ("security", "star", "deterministic", 50, 1.0),
            ("security", "mesh", "llm", 200, 2.0),
        ]
    )
    groups = group_stats(frame)
    assert set(groups["note"]) == {"insufficient_samples"}
    assert groups["total_tokens_std"].isna().all() and groups["total_tokens_ci95_low"].isna().all()
    kruskal = kruskal_by_domain(frame)
    assert {r.note for r in kruskal} == {"insufficient_samples"}
    assert all(r.p_value is None for r in kruskal)
    mwu = mannwhitney_routing(frame)
    assert {r.note for r in mwu} == {"insufficient_samples"} and all(r.p_value is None for r in mwu)


def test_kruskal_wallis_across_topologies(runs: pd.DataFrame) -> None:
    results = {(r.domain, r.metric): r for r in kruskal_by_domain(runs)}
    assert len(results) == 3 * 4
    for domain in DOMAINS:
        tokens = results[(domain, "total_tokens")]
        assert tokens.groups == TOPOLOGIES and tokens.n_per_group == [ITERATIONS] * 6
        assert tokens.statistic is not None and tokens.statistic > 0
        assert 0 < tokens.p_value < 0.05  # token cost genuinely differs by topology
        assert 0 <= tokens.p_value <= tokens.p_adjusted <= 1
        assert 0 < tokens.effect_size <= 1
        accuracy = results[(domain, "accuracy_score")]
        assert accuracy.note == "no_variance" and accuracy.p_value is None  # mock: all 1.0


def test_mann_whitney_llm_vs_deterministic(runs: pd.DataFrame) -> None:
    results = mannwhitney_routing(runs)
    assert len(results) == 3 * 2 * 3
    for result in (r for r in results if r.metric == "total_tokens"):
        assert result.groups == ["llm", "deterministic"]
        assert result.n_per_group == [ITERATIONS, ITERATIONS]
        assert result.statistic == ITERATIONS * ITERATIONS  # llm always uses more tokens
        assert result.effect_size == 1.0 and result.p_value is not None and result.p_value < 0.1
    accuracy = [r for r in results if r.metric == "accuracy_score"]
    assert all(r.note == "no_variance" for r in accuracy)


def test_holm_adjustment() -> None:
    assert holm_adjust([0.01, 0.04, 0.03, None]) == pytest.approx([0.03, 0.06, 0.06, None])
    assert holm_adjust([0.9, 0.8]) == pytest.approx([1.0, 1.0])
    assert holm_adjust([]) == []


def test_hybrid_savings_and_rankings(runs: pd.DataFrame) -> None:
    savings = hybrid_savings(runs)
    assert len(savings) == 6
    for row in savings.itertuples():
        cell = runs[(runs["domain"] == row.domain) & (runs["topology"] == row.topology)]
        llm = cell[cell["routing_mode"] == "llm"]["total_tokens"].mean()
        det = cell[cell["routing_mode"] == "deterministic"]["total_tokens"].mean()
        assert row.token_savings_pct == pytest.approx((llm - det) / llm * 100, abs=0.01)
        assert 50 < row.token_savings_pct < 90

    analysis = analyze(runs)
    assert analysis.overall_savings_pct == pytest.approx(
        (savings["llm_tokens_mean"].mean() - savings["deterministic_tokens_mean"].mean())
        / savings["llm_tokens_mean"].mean() * 100,
        abs=0.01,
    )
    assert analysis.cheapest is not None and analysis.cheapest["routing_mode"] == "deterministic"
    assert list(analysis.best_per_domain["domain"]) == sorted(DOMAINS)


def test_rankings_are_domain_balanced() -> None:
    # Ten cheap runs in one domain must not make 'chain' look cheaper overall.
    rows = [("security", "chain", "llm", 100, 1.0)] * 10 + [("finance", "chain", "llm", 1000, 1.0)] * 2
    rows += [("security", "star", "llm", 400, 1.0)] * 2 + [("finance", "star", "llm", 500, 1.0)] * 2
    groups = group_stats(synthetic(rows))
    balanced = domain_balanced(groups).set_index("topology")
    assert balanced.loc["chain", "total_tokens_mean"] == 550
    assert cheapest_topology(groups)["topology"] == "star"


def test_analyze_db_counts_failed_runs_separately(tmp_path: Path) -> None:
    db = tmp_path / "t.db"

    def broken(
        config: FrameworkConfig, sandbox: BaseSandbox, llm: BaseLLMProvider, tp: TracerProvider
    ) -> Mapping[str, Participant]:
        if config.selected_communication_topology == "chain":
            raise RuntimeError("boom")
        return native_agents(config, sandbox, llm, tp, skills_dir=SKILLS_DIR)

    asyncio.run(
        BenchmarkRunner(
            ["finance"], ["star", "chain"], db_path=db, config_dir=CONFIG_DIR, agent_builder=broken
        ).run()
    )
    analysis = analyze_db(db)
    assert (analysis.n_runs, analysis.failed_runs) == (1, 1)


# --------------------------------------------------------------------------- #
# 2. Figures
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("key", sorted(FIGURES))
def test_figures_are_written_at_300_dpi(artifacts_dir: Path, key: str) -> None:
    png = artifacts_dir / f"{FIGURES[key]}.png"
    assert png.is_file() and png.stat().st_size > 5 * 1024
    assert png.with_suffix(".pdf").is_file() and png.with_suffix(".pdf").stat().st_size > 5 * 1024
    height, width = mpimg.imread(png).shape[:2]
    assert width >= 1800 and height >= 800  # >= 6 in wide at 300 DPI


def test_generate_figures_rejects_empty_data(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no successful runs"):
        generate_figures(analyze(load_runs(tmp_path / "missing.db")), tmp_path)


def test_pareto_front_keeps_only_non_dominated_points() -> None:
    points = [(100, 9), (200, 3), (150, 5), (300, 1), (250, 4), (120, 9)]
    assert pareto_front(points) == [0, 2, 1, 3]


# --------------------------------------------------------------------------- #
# 3. LaTeX tables
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", ["table_overall_benchmark.tex", "table_hybrid_routing.tex"])
def test_latex_tables_use_booktabs(artifacts_dir: Path, name: str) -> None:
    tex = (artifacts_dir / name).read_text()
    for token in (r"\begin{tabular}", r"\end{tabular}", r"\toprule", r"\midrule", r"\bottomrule"):
        assert token in tex, token
    assert r"\begin{table}" in tex and r"\caption{" in tex and r"\label{tab:" in tex
    assert r"\textbf{" in tex
    assert tex.count("{") == tex.count("}")  # balanced braces


def test_overall_table_bolds_the_best_value_per_domain(runs: pd.DataFrame, tmp_path: Path) -> None:
    tex = export_tables(analyze(runs), tmp_path)["overall"].read_text()
    security_block = tex.split(r"\midrule")[1]
    lines = [line for line in security_block.splitlines() if "&" in line]
    assert len(lines) == 8
    cheapest = int(runs[runs["domain"] == "security"].groupby(["topology", "routing_mode"])["total_tokens"].mean().min())
    assert rf"\textbf{{{cheapest} $\pm$ 0}}" in security_block
    # Every row is accurate (mock data), so every accuracy cell ties for best.
    assert all(r"\textbf{1.000" in line for line in lines)


def test_hybrid_table_lists_star_and_tree_with_p_values(artifacts_dir: Path) -> None:
    tex = (artifacts_dir / "table_hybrid_routing.tex").read_text()
    data_rows = [line for line in tex.splitlines() if re.match(r"\s*(security|finance|software) &", line)]
    assert len(data_rows) == 6
    assert all("%" in row for row in data_rows)
    assert re.search(r"\\textbf\{\d+\.\d\\%\}", tex)


def test_latex_escaping() -> None:
    assert escape("p_value & 50% #1") == r"p\_value \& 50\% \#1"


# --------------------------------------------------------------------------- #
# 4. Report
# --------------------------------------------------------------------------- #


def test_statistical_report_has_findings_tests_and_figure_links(artifacts_dir: Path) -> None:
    report = (artifacts_dir / "statistical_report.md").read_text()
    for heading in ("## Executive findings", "## Statistical significance", "## Figures"):
        assert heading in report
    assert "Best topology per domain" in report and "Cheapest topology overall" in report
    assert "Hybrid deterministic token savings" in report
    assert "Kruskal-Wallis" in report and "Mann-Whitney" in report
    for stem in FIGURES.values():
        assert f"]({stem}.png)" in report
        assert (artifacts_dir / f"{stem}.png").is_file()
    assert "scripted mock provider" in report  # provenance warning for mock-only data
    assert (artifacts_dir / "group_statistics.csv").is_file()


def test_run_analysis_without_data_raises(tmp_path: Path) -> None:
    with pytest.raises(NoDataError):
        run_analysis(tmp_path / "missing.db", tmp_path / "out")


# --------------------------------------------------------------------------- #
# 5. Resilient batch runner
# --------------------------------------------------------------------------- #


async def test_resume_executes_zero_duplicate_runs(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    first = batch(db)
    records = await first.run()
    assert len(records) == 6 and all(r.status == "ok" for r in records)

    again = batch(db, resume=True)
    assert await again.run() == []
    assert len(again.skipped) == 6
    assert row_count(db) == 6
    duplicates = row_count(
        db,
        "rowid NOT IN (SELECT MIN(rowid) FROM benchmark_runs "
        "GROUP BY domain, topology, routing_mode, iteration)",
    )
    assert duplicates == 0


async def test_resume_continues_an_interrupted_sweep(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    await batch(db, iterations=1).run()
    resumed = batch(db, iterations=3, resume=True)
    records = await resumed.run()
    assert sorted({r.iteration for r in records}) == [2, 3] and len(records) == 6
    assert len(resumed.skipped) == 3 and row_count(db) == 9

    fresh = batch(db, iterations=1, resume=False)
    assert len(await fresh.run()) == 3  # resume off: everything runs again


async def test_resume_retries_failed_runs_and_is_keyed_by_model(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    calls = {"n": 0}

    def flaky(
        config: FrameworkConfig, sandbox: BaseSandbox, llm: BaseLLMProvider, tp: TracerProvider
    ) -> Mapping[str, Participant]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient failure")
        return native_agents(config, sandbox, llm, tp, skills_dir=SKILLS_DIR)

    first = await batch(db, topologies=["chain"], iterations=1, agent_builder=flaky).run()
    assert [r.status for r in first] == ["error"]
    retried = await batch(db, topologies=["chain"], iterations=1, resume=True).run()
    assert [r.status for r in retried] == ["ok"]

    other_model = batch(db, topologies=["chain"], iterations=1, resume=True, model="llama3.2:3b")
    records = await other_model.run()
    assert len(records) == 1 and records[0].model == "llama3.2:3b"


async def test_per_run_timeout_is_recorded_and_the_sweep_continues(tmp_path: Path) -> None:
    db = tmp_path / "t.db"

    class Stuck:
        role_description = "never answers"

        def __init__(self, agent_id: str) -> None:
            self.agent_id = agent_id

        async def act(self, message: str, sender_id: str = "SYSTEM", run_id: str = "default") -> Any:
            await asyncio.sleep(30)

    def builder(
        config: FrameworkConfig, sandbox: BaseSandbox, llm: BaseLLMProvider, tp: TracerProvider
    ) -> Mapping[str, Participant]:
        if config.selected_communication_topology == "star":
            return {p.agent_id: Stuck(p.agent_id) for p in config.agent_swarm_factory}
        return native_agents(config, sandbox, llm, tp, skills_dir=SKILLS_DIR)

    runner = batch(db, routing_modes=["llm"], iterations=1, run_timeout_s=0.3, agent_builder=builder)
    records = await runner.run()
    by_topology = {r.topology: r for r in records}
    assert by_topology["star"].status == "error"
    assert by_topology["star"].error == "TimeoutError: run exceeded 0.3s"
    assert by_topology["star"].model == "llama3:8b"
    assert by_topology["chain"].status == "ok"
    assert row_count(db) == 2


def _ollama(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def test_check_ollama_reports_readiness() -> None:
    tags = {"models": [{"name": "llama3:8b"}, {"name": "qwen2.5"}]}
    transport = _ollama(lambda request: httpx.Response(200, json=tags))
    ready = check_ollama("llama3:8b", transport=transport)
    assert ready.ready and ready.available_models == ["llama3:8b", "qwen2.5:latest"]
    assert check_ollama("qwen2.5:latest", transport=transport).ready  # untagged = :latest
    missing = check_ollama("mistral:7b", transport=transport)
    assert missing.reachable and not missing.ready
    assert "ollama pull mistral:7b" in missing.explain()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    down = check_ollama("llama3:8b", transport=_ollama(refuse))
    assert not down.reachable and "ollama serve" in down.explain()


async def test_ollama_preflight_blocks_the_batch_before_any_run(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    transport = _ollama(lambda request: httpx.Response(200, json={"models": []}))
    runner = batch(db, provider="ollama", ollama_transport=transport)
    with pytest.raises(OllamaUnavailableError, match="ollama pull llama3:8b"):
        await runner.run()
    assert not db.exists()


# --------------------------------------------------------------------------- #
# 6. CLI
# --------------------------------------------------------------------------- #


def test_cli_analyze_smoke(seeded_db: Path, tmp_path: Path) -> None:
    out = tmp_path / "reports"
    proc = subprocess.run(
        [sys.executable, "-m", "agent_bench.cli", "analyze", "--db", str(seeded_db), "--out", str(out)],
        cwd=ROOT,
        env=os.environ | {"PYTHONPATH": str(ROOT / "src"), "MPLBACKEND": "Agg"},
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    assert (out / "statistical_report.md").is_file()
    assert f"Analysed {SEED_RUNS} runs" in proc.stdout
    assert len(list(out.glob("fig*.png"))) == 4 and len(list(out.glob("*.tex"))) == 2


def test_cli_analyze_without_data_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["analyze", "--db", str(tmp_path / "none.db"), "--out", str(tmp_path / "o")]) == 1
    assert "no successful benchmark runs" in capsys.readouterr().err


def test_cli_batch_resume_skips_completed_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = [
        "batch", "--domains", "finance", "--topologies", "chain", "--iterations", "2",
        "--provider", "mock", "--resume", "--db-path", str(tmp_path / "t.db"),
        "--output-dir", str(tmp_path / "exports"), "--config-dir", str(CONFIG_DIR),
        "--skills-dir", str(SKILLS_DIR),
    ]
    assert cli.main(args) == 0
    assert "Executed: 2 ok=2 failed=0 skipped=0" in capsys.readouterr().out
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "2 already completed, 0 to execute" in out and "Executed: 0" in out


def test_cli_batch_reports_unreachable_ollama(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        [
            "batch", "--domains", "finance", "--topologies", "chain", "--iterations", "1",
            "--provider", "ollama", "--ollama-url", "http://127.0.0.1:9",
            "--db-path", str(tmp_path / "t.db"), "--config-dir", str(CONFIG_DIR),
        ]
    )
    assert code == 1 and "ollama serve" in capsys.readouterr().err
    assert not (tmp_path / "t.db").exists()
