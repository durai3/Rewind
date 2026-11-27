"""Executive HTML report: single portable file with embedded figures, KPIs, and recommendation."""

from __future__ import annotations

import asyncio
import importlib.util
import re
from pathlib import Path

import pytest

from agent_bench.analytics import analyze_db, generate_figures
from agent_bench.analytics.html_report import generate_executive_html_report, recommendations
from agent_bench.analytics.report import NoDataError
from agent_bench.runner import BenchmarkRunner

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "configs"
SKILLS_DIR = ROOT / "skills"
DOMAINS = ["security", "finance", "software"]
TOPOLOGIES = ["star", "tree", "mesh", "chain"]


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db = tmp_path_factory.mktemp("html_report") / "logs" / "telemetry_metrics.db"
    runner = BenchmarkRunner(
        DOMAINS,  # type: ignore[arg-type]
        TOPOLOGIES,  # type: ignore[arg-type]
        ["llm", "deterministic"],
        iterations=2,
        db_path=db,
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
    )
    records = asyncio.run(runner.run())
    assert records and all(r.status == "ok" for r in records)
    return db


@pytest.fixture(scope="module")
def figures_dir(seeded_db: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("figures")
    generate_figures(analyze_db(seeded_db), out)
    return out


@pytest.fixture(scope="module")
def report_html(seeded_db: Path, figures_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> str:
    out = tmp_path_factory.mktemp("exec") / "nested" / "executive_report.html"
    path = generate_executive_html_report(seeded_db, figures_dir, out)
    assert path == out and path.is_file()
    return path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #


def test_report_embeds_all_four_figures_as_base64_png(report_html: str) -> None:
    images = re.findall(r'<img src="data:image/png;base64,([A-Za-z0-9+/=]+)"', report_html)
    assert len(images) == 4
    assert all(len(b64) > 1000 for b64 in images)
    for number in range(1, 5):
        assert f"Figure {number}." in report_html


def test_report_has_kpis_domains_table_and_recommendation(report_html: str) -> None:
    for section in (
        "Total Runs",
        "Best Topology per Domain",
        "Hybrid Deterministic Token Savings",
        "Configuration Comparison",
        "Architectural Recommendation",
        "Cost-First",
        "Speed-First",
        "Accuracy-First",
    ):
        assert section in report_html
    for domain in DOMAINS:
        assert domain in report_html
    # one table row per (domain, topology, routing) group
    rows = re.findall(r"<tr class=\"(?:best)?\">", report_html)
    assert len(rows) == len(DOMAINS) * (len(TOPOLOGIES) + 2)
    assert report_html.count('<span class="badge">best</span>') == len(DOMAINS)


def test_report_is_offline_and_print_ready(report_html: str) -> None:
    assert report_html.startswith("<!doctype html>")
    assert "@media print" in report_html
    assert not re.search(r"""(?:src|href)=["']https?://""", report_html)
    assert "@import" not in report_html


def test_report_totals_match_the_analysis(seeded_db: Path, report_html: str) -> None:
    analysis = analyze_db(seeded_db)
    assert f'<p class="kpi-value">{analysis.n_runs:,}</p>' in report_html
    assert f"{analysis.overall_savings_pct:,.1f}%" in report_html
    picks = recommendations(analysis)
    assert set(picks) == {"cost", "speed", "accuracy"}
    cheapest = analysis.cheapest
    assert cheapest is not None
    assert (picks["cost"]["topology"], picks["cost"]["routing_mode"]) == (
        cheapest["topology"], cheapest["routing_mode"]
    )


def test_missing_figures_are_skipped(seeded_db: Path, tmp_path: Path) -> None:
    html = generate_executive_html_report(seeded_db, tmp_path / "empty", tmp_path / "r.html")
    text = html.read_text(encoding="utf-8")
    assert "data:image/png;base64," not in text
    assert "No figures found" in text


def test_empty_database_raises(tmp_path: Path) -> None:
    with pytest.raises(NoDataError):
        generate_executive_html_report(tmp_path / "missing.db", tmp_path, tmp_path / "r.html")


def test_export_script_writes_the_report(
    seeded_db: Path, figures_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = importlib.util.spec_from_file_location(
        "export_executive_report", ROOT / "scripts" / "export_executive_report.py"
    )
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    out = tmp_path / "executive_report.html"
    code = script.main(["--db", str(seeded_db), "--figures", str(figures_dir), "--out", str(out)])
    assert code == 0 and out.is_file()
    assert "data:image/png;base64," in out.read_text(encoding="utf-8")
    assert "self-contained" in capsys.readouterr().out
    assert script.main(["--db", str(tmp_path / "nope.db")]) == 1
